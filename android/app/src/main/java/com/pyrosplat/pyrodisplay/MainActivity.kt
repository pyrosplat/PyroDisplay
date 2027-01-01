package com.pyrosplat.pyrodisplay

import android.app.Activity
import android.app.AlertDialog
import android.app.DownloadManager
import android.content.Context
import android.content.Intent
import android.content.SharedPreferences
import android.graphics.Bitmap
import android.graphics.Color
import android.graphics.Typeface
import android.view.Gravity
import android.net.Uri
import android.net.wifi.WifiManager
import android.os.Build
import android.os.Bundle
import android.os.Environment
import android.os.Handler
import android.os.Looper
import android.text.InputType
import android.view.View
import android.view.WindowManager
import android.webkit.CookieManager
import android.webkit.JsResult
import android.webkit.URLUtil
import android.webkit.ValueCallback
import android.webkit.WebChromeClient
import android.webkit.WebResourceError
import android.webkit.WebResourceRequest
import android.webkit.WebSettings
import android.webkit.WebView
import android.webkit.WebViewClient
import android.widget.Button
import android.widget.EditText
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.LinearLayout
import android.widget.ProgressBar
import android.widget.TextView
import android.widget.Toast
import org.json.JSONArray
import org.json.JSONObject
import java.net.DatagramPacket
import java.net.DatagramSocket
import java.net.HttpURLConnection
import java.net.InetAddress
import java.net.URL
import kotlin.concurrent.thread

/** One computer running the PyroDisplay server. */
data class Computer(val name: String, val host: String, val port: Int) {
    val base: String get() = "http://$host:$port"
}

/**
 * A full-screen window onto a PyroDisplay server. Long-press anywhere for the menu: switch computer, find computers,
 * open settings, keep-awake, app update. All of the display itself is served by the computer, so it updates there.
 */
class MainActivity : Activity() {
    private lateinit var web: WebView
    private lateinit var overlay: LinearLayout
    private lateinit var statusTitle: TextView
    private lateinit var statusDetail: TextView
    private lateinit var spinner: ProgressBar
    private lateinit var statusButtons: LinearLayout
    private var loadFailed = false
    private lateinit var prefs: SharedPreferences
    private val computers = mutableListOf<Computer>()
    private var current = 0
    private val handler = Handler(Looper.getMainLooper())
    private var retry: Runnable? = null
    private var fileCallback: ValueCallback<Array<Uri>>? = null

    private val repo = "pyrosplat/PyroDisplay"
    private val fileRequest = 41

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)
        prefs = getSharedPreferences("pyrodisplay", MODE_PRIVATE)
        loadComputers()
        applyScreenFlags()

        web = WebView(this)
        web.setBackgroundColor(0xFF000000.toInt())
        val root = FrameLayout(this)
        root.setBackgroundColor(Color.BLACK)
        root.addView(web, FrameLayout.LayoutParams(-1, -1))
        buildOverlay()
        root.addView(overlay, FrameLayout.LayoutParams(-1, -1))
        setContentView(root)
        setupWebView()
        showStatus("PyroDisplay", "Starting...", spin = true)

        if (computers.isEmpty()) {
            findAndPick(first = true)
        } else {
            openCurrent()
        }
        checkAppUpdate(manual = false)
    }

    // ------------------------------------------------------------------ web view
    @Suppress("SetJavaScriptEnabled")
    private fun setupWebView() {
        val s = web.settings
        s.javaScriptEnabled = true
        s.domStorageEnabled = true
        s.mediaPlaybackRequiresUserGesture = false
        s.cacheMode = WebSettings.LOAD_DEFAULT
        s.userAgentString = s.userAgentString + " PyroDisplayApp/" + appVersion()
        CookieManager.getInstance().setAcceptCookie(true)

        web.isLongClickable = true
        web.isHapticFeedbackEnabled = false
        web.setOnLongClickListener { showMenu(); true }

        web.webViewClient = object : WebViewClient() {
            override fun shouldOverrideUrlLoading(view: WebView, request: WebResourceRequest): Boolean {
                val url = request.url
                val cur = computers.getOrNull(current)
                if (cur != null && url.host == cur.host) return false
                if (url.scheme == "http" || url.scheme == "https") {
                    try { startActivity(Intent(Intent.ACTION_VIEW, url)) } catch (e: Exception) { /* no browser */ }
                    return true
                }
                return false
            }

            override fun onPageStarted(view: WebView, url: String?, favicon: Bitmap?) {
                cancelRetry()
                loadFailed = false
            }

            override fun onPageFinished(view: WebView, url: String?) {
                // Keep the status screen up until the display page has really loaded (an error page does not count).
                if (!loadFailed) hideStatus()
            }

            override fun onReceivedError(view: WebView, request: WebResourceRequest, error: WebResourceError) {
                if (request.isForMainFrame) { loadFailed = true; showOffline() }
            }
        }

        web.webChromeClient = object : WebChromeClient() {
            override fun onJsAlert(view: WebView, url: String?, message: String?, result: JsResult): Boolean {
                AlertDialog.Builder(this@MainActivity).setMessage(message)
                    .setPositiveButton("OK") { _, _ -> result.confirm() }
                    .setOnCancelListener { result.cancel() }.show()
                return true
            }

            override fun onJsConfirm(view: WebView, url: String?, message: String?, result: JsResult): Boolean {
                AlertDialog.Builder(this@MainActivity).setMessage(message)
                    .setPositiveButton("OK") { _, _ -> result.confirm() }
                    .setNegativeButton("Cancel") { _, _ -> result.cancel() }
                    .setOnCancelListener { result.cancel() }.show()
                return true
            }

            override fun onShowFileChooser(
                webView: WebView?, callback: ValueCallback<Array<Uri>>?, params: WebChromeClient.FileChooserParams?
            ): Boolean {
                if (callback == null || params == null) return false
                fileCallback?.onReceiveValue(null)
                fileCallback = callback
                return try {
                    startActivityForResult(params.createIntent(), fileRequest)
                    true
                } catch (e: Exception) {
                    fileCallback = null
                    false
                }
            }
        }

        // Settings has a "Download settings" link; hand downloads to the system downloader.
        web.setDownloadListener { url, userAgent, contentDisposition, mimeType, _ ->
            try {
                val req = DownloadManager.Request(Uri.parse(url))
                req.setMimeType(mimeType)
                req.addRequestHeader("User-Agent", userAgent)
                req.setNotificationVisibility(DownloadManager.Request.VISIBILITY_VISIBLE_NOTIFY_COMPLETED)
                req.setDestinationInExternalPublicDir(Environment.DIRECTORY_DOWNLOADS, URLUtil.guessFileName(url, contentDisposition, mimeType))
                (getSystemService(Context.DOWNLOAD_SERVICE) as DownloadManager).enqueue(req)
                Toast.makeText(this, "Downloading...", Toast.LENGTH_SHORT).show()
            } catch (e: Exception) {
                Toast.makeText(this, "Could not download: " + e.message, Toast.LENGTH_LONG).show()
            }
        }
    }

    @Suppress("DEPRECATION")
    override fun onActivityResult(requestCode: Int, resultCode: Int, data: Intent?) {
        if (requestCode == fileRequest) {
            val result = if (resultCode == RESULT_OK && data != null) WebChromeClient.FileChooserParams.parseResult(resultCode, data) else null
            fileCallback?.onReceiveValue(result)
            fileCallback = null
            return
        }
        super.onActivityResult(requestCode, resultCode, data)
    }

    private fun openCurrent() {
        val c = computers.getOrNull(current) ?: return
        cancelRetry()
        showStatus("Connecting to " + c.name, c.base, spin = true)
        web.loadUrl(c.base + "/?kiosk=1")
    }

    private fun openSettings() {
        val c = computers.getOrNull(current) ?: return
        web.loadUrl(c.base + "/settings")
    }

    /** The computer cannot be reached (asleep, restarting after an update): keep trying until it answers. */
    private fun showOffline() {
        val c = computers.getOrNull(current)
        val name = c?.name ?: "your computer"
        showStatus("Waiting for $name", (c?.base ?: "") + "\nTrying again every few seconds.", spin = true, buttons = true)
        cancelRetry()
        retry = Runnable {
            val cur = computers.getOrNull(current)
            if (cur != null) web.loadUrl(cur.base + "/?kiosk=1")   // quietly: the status screen stays as it is
        }
        handler.postDelayed(retry!!, 5000)
    }

    // ------------------------------------------------------------------ status screen (logo and what the app is doing)
    private fun dp(v: Int): Int = (v * resources.displayMetrics.density).toInt()

    private fun buildOverlay() {
        overlay = LinearLayout(this)
        overlay.orientation = LinearLayout.VERTICAL
        overlay.gravity = Gravity.CENTER
        overlay.setBackgroundColor(Color.BLACK)
        overlay.setPadding(dp(28), dp(28), dp(28), dp(28))
        overlay.isClickable = true
        overlay.setOnLongClickListener { showMenu(); true }

        val logo = ImageView(this)
        logo.setImageResource(R.mipmap.ic_launcher)
        overlay.addView(logo, LinearLayout.LayoutParams(dp(96), dp(96)))

        val name = TextView(this)
        name.text = "PyroDisplay"
        name.setTextColor(0xFFF1F4F9.toInt())
        name.textSize = 26f
        name.typeface = Typeface.DEFAULT_BOLD
        name.gravity = Gravity.CENTER
        name.setPadding(0, dp(14), 0, dp(26))
        overlay.addView(name)

        spinner = ProgressBar(this)
        spinner.isIndeterminate = true
        if (Build.VERSION.SDK_INT >= 21) spinner.indeterminateTintList = android.content.res.ColorStateList.valueOf(0xFF38BDF8.toInt())
        overlay.addView(spinner, LinearLayout.LayoutParams(dp(40), dp(40)))

        statusTitle = TextView(this)
        statusTitle.setTextColor(0xFFE6EBF2.toInt())
        statusTitle.textSize = 20f
        statusTitle.gravity = Gravity.CENTER
        statusTitle.setPadding(0, dp(18), 0, dp(6))
        overlay.addView(statusTitle)

        statusDetail = TextView(this)
        statusDetail.setTextColor(0xFF9AA6B8.toInt())
        statusDetail.textSize = 15f
        statusDetail.gravity = Gravity.CENTER
        overlay.addView(statusDetail)

        statusButtons = LinearLayout(this)
        statusButtons.orientation = LinearLayout.VERTICAL
        statusButtons.gravity = Gravity.CENTER
        statusButtons.setPadding(0, dp(22), 0, 0)
        statusButtons.addView(statusButton("Search this network again") { findAndPick(first = computers.isEmpty()) })
        statusButtons.addView(statusButton("Type an address") { askAddress() })
        overlay.addView(statusButtons)

        val hint = TextView(this)
        hint.text = "Long-press for the menu"
        hint.setTextColor(0xFF5E6B7E.toInt())
        hint.textSize = 13f
        hint.gravity = Gravity.CENTER
        hint.setPadding(0, dp(26), 0, 0)
        overlay.addView(hint)
    }

    private fun statusButton(label: String, action: () -> Unit): Button {
        val b = Button(this)
        b.text = label
        b.isAllCaps = false
        b.setTextColor(0xFFE6EBF2.toInt())
        b.setBackgroundColor(0xFF1D2736.toInt())
        val lp = LinearLayout.LayoutParams(dp(260), LinearLayout.LayoutParams.WRAP_CONTENT)
        lp.topMargin = dp(8)
        b.layoutParams = lp
        b.setOnClickListener { action() }
        return b
    }

    private fun showStatus(title: String, detail: String, spin: Boolean = true, buttons: Boolean = false) {
        statusTitle.text = title
        statusDetail.text = detail
        spinner.visibility = if (spin) View.VISIBLE else View.INVISIBLE
        statusButtons.visibility = if (buttons) View.VISIBLE else View.GONE
        overlay.visibility = View.VISIBLE
    }

    private fun hideStatus() {
        overlay.visibility = View.GONE
    }

    private fun cancelRetry() {
        retry?.let { handler.removeCallbacks(it) }
        retry = null
    }

    @Suppress("DEPRECATION")
    override fun onBackPressed() {
        if (web.canGoBack()) {
            web.goBack()
        } else {
            super.onBackPressed()
        }
    }

    // ------------------------------------------------------------------ menu
    /** A dark bottom sheet: the computer on top, then short groups (this computer, computers, app). */
    private fun showMenu() {
        val keepOn = prefs.getBoolean("keep_on", true)
        val cur = computers.getOrNull(current)
        val dlg = android.app.Dialog(this)
        dlg.requestWindowFeature(android.view.Window.FEATURE_NO_TITLE)

        val col = LinearLayout(this)
        col.orientation = LinearLayout.VERTICAL
        col.setPadding(dp(8), dp(10), dp(8), dp(14))
        val bg = android.graphics.drawable.GradientDrawable()
        bg.setColor(Color.parseColor("#172023"))
        bg.cornerRadii = floatArrayOf(dp(22).toFloat(), dp(22).toFloat(), dp(22).toFloat(), dp(22).toFloat(), 0f, 0f, 0f, 0f)
        col.background = bg

        fun text(t: String, sp: Float, color: String, bold: Boolean = false) = TextView(this).apply {
            this.text = t; textSize = sp; setTextColor(Color.parseColor(color))
            if (bold) typeface = Typeface.DEFAULT_BOLD
        }
        fun label(t: String) {
            col.addView(text(t.uppercase(), 11f, "#6F8A8A", true).apply {
                letterSpacing = 0.12f; setPadding(dp(16), dp(14), dp(16), dp(4))
            })
        }
        fun row(t: String, value: String? = null, danger: Boolean = false, action: () -> Unit) {
            val r = LinearLayout(this)
            r.orientation = LinearLayout.HORIZONTAL
            r.gravity = Gravity.CENTER_VERTICAL
            r.setPadding(dp(16), 0, dp(16), 0)
            r.minimumHeight = dp(48)
            r.isClickable = true
            r.setBackgroundResource(android.R.drawable.list_selector_background)
            r.addView(text(t, 16f, if (danger) "#F87171" else "#E8F1F0").apply {
                layoutParams = LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f)
            })
            if (value != null) r.addView(text(value, 14f, "#2DD4BF", true))
            r.setOnClickListener { dlg.dismiss(); action() }
            col.addView(r)
        }

        // header: which computer, and the address
        val head = LinearLayout(this)
        head.orientation = LinearLayout.VERTICAL
        head.setPadding(dp(16), dp(6), dp(16), dp(8))
        head.addView(text(cur?.name ?: "PyroDisplay", 20f, "#FFFFFF", true))
        head.addView(text(if (cur != null) cur.host + ":" + cur.port else "No computer yet", 13f, "#8AA0A0"))
        col.addView(head)

        if (cur != null) {
            label("This computer")
            row("Display") { openCurrent() }
            row("Settings page") { openSettings() }
            row("Reload") { web.reload() }
        }
        label("Computers")
        if (computers.size > 1) row("Switch computer", "${computers.size}") { pickComputer() }
        row("Find on this network") { findAndPick(first = false) }
        row("Add by address") { askAddress() }
        if (cur != null) row("Forget " + cur.name, danger = true) { forgetCurrent() }

        label("App")
        row("Keep screen on", if (keepOn) "On" else "Off") {
            prefs.edit().putBoolean("keep_on", !keepOn).apply(); applyScreenFlags()
        }
        row("Check for an update") { checkAppUpdate(manual = true) }
        row("About", appVersion()) {
            AlertDialog.Builder(this).setTitle("PyroDisplay app " + appVersion())
                .setMessage("Created by PyroSplat\nhttps://github.com/$repo").setPositiveButton("OK", null).show()
        }

        val scroll = android.widget.ScrollView(this)
        scroll.addView(col)
        dlg.setContentView(scroll)
        dlg.window?.let { w ->
            w.setBackgroundDrawable(android.graphics.drawable.ColorDrawable(Color.TRANSPARENT))
            w.setLayout(WindowManager.LayoutParams.MATCH_PARENT, WindowManager.LayoutParams.WRAP_CONTENT)
            w.setGravity(Gravity.BOTTOM)
            w.setDimAmount(0.6f)
        }
        dlg.show()
    }

    private fun pickComputer() {
        val names = computers.map { it.name + "  (" + it.host + ")" }.toTypedArray()
        AlertDialog.Builder(this).setTitle("Switch computer")
            .setSingleChoiceItems(names, current) { d, which ->
                current = which; saveComputers(); d.dismiss(); openCurrent()
            }.show()
    }

    private fun forgetCurrent() {
        if (computers.isEmpty()) return
        computers.removeAt(current)
        current = 0
        saveComputers()
        if (computers.isEmpty()) findAndPick(first = true) else openCurrent()
    }

    private fun askAddress() {
        val input = EditText(this)
        input.inputType = InputType.TYPE_CLASS_TEXT or InputType.TYPE_TEXT_VARIATION_URI
        input.hint = "192.168.1.20 or 192.168.1.20:8765"
        AlertDialog.Builder(this).setTitle("Computer address").setView(input)
            .setPositiveButton("Add") { _, _ ->
                val c = parseAddress(input.text.toString())
                if (c == null) Toast.makeText(this, "That does not look like an address", Toast.LENGTH_LONG).show()
                else { addComputer(c); current = computers.indexOfFirst { it.host == c.host && it.port == c.port }; saveComputers(); openCurrent() }
            }
            .setNegativeButton("Cancel", null).show()
    }

    private fun parseAddress(text: String): Computer? {
        var t = text.trim().removePrefix("http://").removePrefix("https://").trimEnd('/')
        if (t.isEmpty() || t.contains('/') || t.contains(' ')) return null
        var port = 8765
        val colon = t.lastIndexOf(':')
        if (colon > 0) {
            port = t.substring(colon + 1).toIntOrNull() ?: return null
            t = t.substring(0, colon)
        }
        if (port !in 1..65535 || t.isEmpty()) return null
        return Computer(t, t, port)
    }

    private fun addComputer(c: Computer) {
        val i = computers.indexOfFirst { it.host == c.host && it.port == c.port }
        if (i >= 0) computers[i] = c else computers.add(c)
    }

    // ------------------------------------------------------------------ finding computers
    /** Broadcasts the same question the desktop app asks (UDP 8766) and offers whatever answers. */
    private fun findAndPick(first: Boolean) {
        cancelRetry()
        showStatus("Looking for PyroDisplay", "Searching this network...", spin = true)
        thread {
            val found = discover()
            runOnUiThread {
                if (found.isEmpty()) {
                    if (first || computers.isEmpty()) {
                        showStatus("No computers found",
                            "Make sure PyroDisplay is running on your computer and that this device is on the same Wi-Fi.",
                            spin = false, buttons = true)
                    } else {
                        hideStatus()
                        AlertDialog.Builder(this).setTitle("No computers found")
                            .setMessage("Make sure PyroDisplay is running on your computer and this device is on the same Wi-Fi. You can also type the address.")
                            .setPositiveButton("Type an address") { _, _ -> askAddress() }
                            .setNegativeButton("Cancel", null).show()
                    }
                } else if (found.size == 1) {
                    addComputer(found[0]); current = computers.indexOfFirst { it.host == found[0].host && it.port == found[0].port }
                    saveComputers(); openCurrent()
                } else {
                    showStatus("Found " + found.size + " computers", "Pick the one you want to show.", spin = false)
                    val names = found.map { it.name + "  (" + it.host + ")" }.toTypedArray()
                    AlertDialog.Builder(this).setTitle("Pick a computer")
                        .setItems(names) { _, which ->
                            found.forEach { addComputer(it) }
                            val pick = found[which]
                            current = computers.indexOfFirst { it.host == pick.host && it.port == pick.port }
                            saveComputers(); openCurrent()
                        }.setCancelable(!first)
                        .setOnCancelListener {
                            if (computers.isNotEmpty()) hideStatus()
                            else showStatus("No computer chosen", "Search again, or type an address.", spin = false, buttons = true)
                        }.show()
                }
            }
        }
    }

    private fun discover(): List<Computer> {
        val out = LinkedHashMap<String, Computer>()
        try {
            val targets = mutableListOf("255.255.255.255")
            try {
                @Suppress("DEPRECATION")
                val d = (applicationContext.getSystemService(Context.WIFI_SERVICE) as WifiManager).dhcpInfo
                if (d != null && d.ipAddress != 0 && d.netmask != 0) {
                    val b = (d.ipAddress and d.netmask) or d.netmask.inv()
                    targets.add(String.format("%d.%d.%d.%d", b and 0xff, (b shr 8) and 0xff, (b shr 16) and 0xff, (b shr 24) and 0xff))
                }
            } catch (e: Exception) { /* no Wi-Fi info: the global broadcast still goes out */ }
            val socket = DatagramSocket()
            socket.broadcast = true
            socket.soTimeout = 300
            val question = "PYRODISPLAY?".toByteArray()
            for (t in targets) {
                try { socket.send(DatagramPacket(question, question.size, InetAddress.getByName(t), 8766)) } catch (e: Exception) { }
            }
            val end = System.currentTimeMillis() + 1800
            val buf = ByteArray(2048)
            while (System.currentTimeMillis() < end) {
                try {
                    val p = DatagramPacket(buf, buf.size)
                    socket.receive(p)
                    val info = JSONObject(String(p.data, 0, p.length))
                    val host = p.address.hostAddress ?: continue
                    val port = info.optInt("port", 8765)
                    val name = info.optString("name", "PyroDisplay").take(40)
                    out["$host:$port"] = Computer(name, host, port)
                } catch (e: java.net.SocketTimeoutException) {
                    continue
                } catch (e: Exception) {
                    continue
                }
            }
            socket.close()
        } catch (e: Exception) { /* network off */ }
        return out.values.sortedBy { it.name.lowercase() }
    }

    // ------------------------------------------------------------------ saved list
    private fun loadComputers() {
        computers.clear()
        try {
            val arr = JSONArray(prefs.getString("computers", "[]"))
            for (i in 0 until arr.length()) {
                val o = arr.getJSONObject(i)
                computers.add(Computer(o.getString("name"), o.getString("host"), o.getInt("port")))
            }
        } catch (e: Exception) { computers.clear() }
        current = prefs.getInt("current", 0).coerceIn(0, maxOf(0, computers.size - 1))
    }

    private fun saveComputers() {
        val arr = JSONArray()
        computers.forEach { arr.put(JSONObject().put("name", it.name).put("host", it.host).put("port", it.port)) }
        prefs.edit().putString("computers", arr.toString()).putInt("current", current).apply()
    }

    // ------------------------------------------------------------------ full screen, keep awake
    @Suppress("DEPRECATION")
    private fun applyScreenFlags() {
        if (prefs.getBoolean("keep_on", true)) window.addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        else window.clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON)
        if (Build.VERSION.SDK_INT >= 28) {
            val lp = window.attributes
            lp.layoutInDisplayCutoutMode = WindowManager.LayoutParams.LAYOUT_IN_DISPLAY_CUTOUT_MODE_SHORT_EDGES
            window.attributes = lp
        }
        window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
            or View.SYSTEM_UI_FLAG_HIDE_NAVIGATION or View.SYSTEM_UI_FLAG_FULLSCREEN
            or View.SYSTEM_UI_FLAG_LAYOUT_STABLE or View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
            or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN)
    }

    override fun onWindowFocusChanged(hasFocus: Boolean) {
        super.onWindowFocusChanged(hasFocus)
        if (hasFocus) applyScreenFlags()
    }

    private var pausedAt = 0L

    override fun onResume() {
        super.onResume()
        web.onResume()
        // After a long sleep the computer may have restarted, so load the display fresh (but not while a file is being picked).
        if (pausedAt > 0 && fileCallback == null && System.currentTimeMillis() - pausedAt > 60_000 && computers.isNotEmpty()) openCurrent()
        pausedAt = 0
    }

    override fun onPause() {
        pausedAt = System.currentTimeMillis()
        web.onPause()
        super.onPause()
    }

    override fun onDestroy() {
        cancelRetry()
        super.onDestroy()
    }

    // ------------------------------------------------------------------ app update (a notice only; you choose to download)
    private fun appVersion(): String = try {
        packageManager.getPackageInfo(packageName, 0).versionName ?: "0"
    } catch (e: Exception) { "0" }

    private fun newer(remote: String, local: String): Boolean {
        val a = remote.trimStart('v', 'V').split(".").map { it.toIntOrNull() ?: 0 }
        val b = local.trimStart('v', 'V').split(".").map { it.toIntOrNull() ?: 0 }
        for (i in 0 until maxOf(a.size, b.size)) {
            val x = a.getOrElse(i) { 0 }
            val y = b.getOrElse(i) { 0 }
            if (x != y) return x > y
        }
        return false
    }

    private fun checkAppUpdate(manual: Boolean) {
        val now = System.currentTimeMillis()
        if (!manual && now - prefs.getLong("update_checked", 0) < 24L * 3600 * 1000) return
        thread {
            var tag: String? = null
            var apk: String? = null
            var page: String? = null
            try {
                val conn = URL("https://api.github.com/repos/$repo/releases/latest").openConnection() as HttpURLConnection
                conn.connectTimeout = 8000
                conn.readTimeout = 8000
                conn.setRequestProperty("Accept", "application/vnd.github+json")
                conn.setRequestProperty("User-Agent", "PyroDisplayApp")
                val body = conn.inputStream.bufferedReader().use { it.readText() }
                val j = JSONObject(body)
                tag = j.optString("tag_name")
                page = j.optString("html_url")
                val assets = j.optJSONArray("assets")
                if (assets != null) {
                    for (i in 0 until assets.length()) {
                        val a = assets.getJSONObject(i)
                        if (a.optString("name").endsWith(".apk")) apk = a.optString("browser_download_url")
                    }
                }
                prefs.edit().putLong("update_checked", now).apply()
            } catch (e: Exception) {
                if (manual) runOnUiThread { Toast.makeText(this, "Could not check for updates", Toast.LENGTH_LONG).show() }
                return@thread
            }
            val t = tag ?: return@thread
            runOnUiThread {
                if (newer(t, appVersion())) {
                    val link = apk ?: page
                    AlertDialog.Builder(this).setTitle("App update available")
                        .setMessage("PyroDisplay app $t is available (you have ${appVersion()}).\nThe display itself updates from the computer's Settings page.")
                        .setPositiveButton("Download") { _, _ ->
                            if (link != null) try { startActivity(Intent(Intent.ACTION_VIEW, Uri.parse(link))) } catch (e: Exception) { }
                        }
                        .setNegativeButton("Later", null).show()
                } else if (manual) {
                    Toast.makeText(this, "You have the latest app (" + appVersion() + ")", Toast.LENGTH_LONG).show()
                }
            }
        }
    }
}

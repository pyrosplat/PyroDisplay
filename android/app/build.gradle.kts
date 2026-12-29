plugins {
    id("com.android.application")
    id("org.jetbrains.kotlin.android")
}

// The app version follows server/VERSION so one tag releases everything (tag v2.3.0 for VERSION 2.3.0).
val appVersion: String = rootProject.file("../server/VERSION").readText().trim()
val versionParts = appVersion.split(".").map { it.toIntOrNull() ?: 0 }

android {
    namespace = "com.pyrosplat.pyrodisplay"
    compileSdk = 34

    defaultConfig {
        applicationId = "com.pyrosplat.pyrodisplay"
        minSdk = 24
        targetSdk = 34
        versionName = appVersion
        versionCode = versionParts[0] * 10000 + versionParts.getOrElse(1) { 0 } * 100 + versionParts.getOrElse(2) { 0 }
    }

    // A fixed, public signing key, so every release installs over the last one. It only proves the APK came from this
    // project's build; it is not a secret (the app holds no accounts or data worth protecting).
    signingConfigs {
        create("release") {
            storeFile = rootProject.file("pyrodisplay.keystore")
            storePassword = "pyrodisplay"
            keyAlias = "pyrodisplay"
            keyPassword = "pyrodisplay"
        }
    }

    buildTypes {
        release {
            isMinifyEnabled = false
            signingConfig = signingConfigs.getByName("release")
        }
    }

    compileOptions {
        sourceCompatibility = JavaVersion.VERSION_17
        targetCompatibility = JavaVersion.VERSION_17
    }
    kotlinOptions {
        jvmTarget = "17"
    }
}

#!/bin/sh
# Open the PyroDisplay ports when a firewall is active (web page 8765/tcp, computer discovery 8766/udp). Never fails the install.
if command -v firewall-cmd >/dev/null 2>&1 && firewall-cmd --state >/dev/null 2>&1; then
  firewall-cmd --permanent --add-port=8765/tcp --add-port=8766/udp >/dev/null 2>&1 && firewall-cmd --reload >/dev/null 2>&1
elif command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -q "Status: active"; then
  ufw allow 8765/tcp >/dev/null 2>&1
  ufw allow 8766/udp >/dev/null 2>&1
fi
exit 0

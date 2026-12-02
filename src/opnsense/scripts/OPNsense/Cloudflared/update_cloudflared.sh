#!/bin/sh
set -e

REPO_NAME="Valuor"
REPO_CONF="/usr/local/etc/pkg/repos/Valuor.conf"
REPO_URL="https://raw.githubusercontent.com/wandersonmaracaipe/os-cloudflared-v2/master/packages"

# When invoked via cron (--auto), honor the auto_update setting in config.xml
if [ "${1:-}" = "--auto" ]; then
    AUTO_ENABLED=$(/usr/local/bin/php -r '
        $xml = @simplexml_load_file("/conf/config.xml");
        if ($xml && isset($xml->OPNsense->Cloudflared->general->auto_update)) {
            echo (string)$xml->OPNsense->Cloudflared->general->auto_update;
        } else {
            echo "1";
        }
    ' 2>/dev/null || echo "1")
    if [ "$AUTO_ENABLED" = "0" ]; then
        echo '{"status":"disabled","message":"Auto-update is disabled in settings."}'
        exit 0
    fi
fi

# Ensure Valuor PKG repository is configured
if [ ! -f "$REPO_CONF" ]; then
    mkdir -p /usr/local/etc/pkg/repos
    cat << EOF > "$REPO_CONF"
${REPO_NAME}: {
  url: "${REPO_URL}",
  signature_type: "none",
  priority: 20,
  enabled: yes
}
EOF
fi

PREV_CF=$(pkg query '%v' cloudflared 2>/dev/null || echo "none")
PREV_PLG=$(pkg query '%v' os-cloudflared-v2 2>/dev/null || echo "none")

if ! env ASSUME_ALWAYS_YES=yes pkg update -q -r "$REPO_NAME" >/dev/null 2>&1; then
    logger -t cloudflared-updater "Failed to update pkg catalog from ${REPO_NAME}."
    echo "{\"status\":\"error\",\"version\":\"${PREV_CF}\",\"message\":\"Failed to fetch Valuor repository catalog.\"}"
    exit 1
fi

REMOTE_CF=$(pkg rquery -r "$REPO_NAME" '%v' cloudflared 2>/dev/null || echo "$PREV_CF")
REMOTE_PLG=$(pkg rquery -r "$REPO_NAME" '%v' os-cloudflared-v2 2>/dev/null || echo "$PREV_PLG")

if [ "$PREV_CF" = "$REMOTE_CF" ] && [ "$PREV_PLG" = "$REMOTE_PLG" ]; then
    echo "{\"status\":\"up_to_date\",\"version\":\"${PREV_CF}\",\"plugin_version\":\"${PREV_PLG}\",\"message\":\"Already running the latest version.\"}"
    exit 0
fi

logger -t cloudflared-updater "Updating cloudflared (${PREV_CF} -> ${REMOTE_CF}) / os-cloudflared-v2 (${PREV_PLG} -> ${REMOTE_PLG})..."

if env ASSUME_ALWAYS_YES=yes pkg upgrade -y -r "$REPO_NAME" cloudflared os-cloudflared-v2 >/tmp/cloudflared-update.log 2>&1; then
    NEW_CF=$(pkg query '%v' cloudflared 2>/dev/null || echo "$REMOTE_CF")
    NEW_PLG=$(pkg query '%v' os-cloudflared-v2 2>/dev/null || echo "$REMOTE_PLG")
    service configd restart >/dev/null 2>&1 || true
    if service cloudflared status >/dev/null 2>&1; then
        service cloudflared restart >/dev/null 2>&1 || true
    fi
    logger -t cloudflared-updater "Updated successfully to cloudflared ${NEW_CF} (plugin ${NEW_PLG})."
    echo "{\"status\":\"updated\",\"previous_version\":\"${PREV_CF}\",\"version\":\"${NEW_CF}\",\"plugin_version\":\"${NEW_PLG}\",\"message\":\"Updated to cloudflared ${NEW_CF}.\"}"
    exit 0
else
    logger -t cloudflared-updater "Package upgrade failed. See /tmp/cloudflared-update.log."
    echo "{\"status\":\"error\",\"version\":\"${PREV_CF}\",\"message\":\"Upgrade failed. Check /tmp/cloudflared-update.log.\"}"
    exit 1
fi

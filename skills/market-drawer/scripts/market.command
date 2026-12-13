#!/bin/zsh
# Build an ordinary stay-open JXA applet using only the system tools on this Mac.
set -eu
here="${0:A:h}"
app="$HOME/Applications/行情抽屉.app"
action="${1:-show}"
case "$action" in
  install|show|expand|collapse|toggle|hide|refresh|quit|status) ;;
  *) print -u2 "可用命令为 install、show、expand、collapse、toggle、hide、refresh、quit、status"; exit 2 ;;
esac
if [[ ! -d "$app" && ("$action" = "hide" || "$action" = "status" || "$action" = "quit") ]]; then
  print '{"mode":"stopped"}'
  exit 0
fi
if [[ -e "$app" ]]; then
  if [[ -L "$app" || "$(/usr/bin/plutil -extract CFBundleIdentifier raw "$app/Contents/Info.plist")" != com.ubrabbit.marketdrawer ]]; then
    print -u2 "发现同名的其他应用，已保留原文件"
    exit 1
  fi
fi
if [[ "$action" = install || ! -d "$app" ]]; then
  /bin/mkdir -p "$HOME/Applications"
  tmp=$(/usr/bin/mktemp -d "$HOME/Applications/.market-drawer.XXXXXX")
  trap '[[ ! -e "$tmp/old.app" ]] || [[ -e "$app" ]] || /bin/mv "$tmp/old.app" "$app"; /bin/rm -rf "$tmp"' EXIT
  build="$tmp/行情抽屉.app"
  /usr/bin/osacompile -l JavaScript -s -o "$build" "$here/app.js"
  info="$build/Contents/Info.plist"
  res="$build/Contents/Resources"
  /usr/bin/plutil -replace CFBundleIdentifier -string com.ubrabbit.marketdrawer "$info"
  /usr/bin/plutil -replace LSUIElement -bool true "$info"
  /usr/bin/plutil -replace LSMultipleInstancesProhibited -bool true "$info"
  /usr/bin/plutil -replace CFBundleShortVersionString -string 1.0 "$info"
  /usr/bin/plutil -replace CFBundleDisplayName -string 行情抽屉 "$info"
  # Remove osacompile's generic privacy prompts. This app uses none of them.
  for k in AppleEvents AppleMusic Calendars Camera Contacts HomeKit Microphone PhotoLibrary Reminders Siri SystemAdministration; do
    /usr/bin/plutil -remove "NS${k}UsageDescription" "$info" 2>/dev/null || true
  done
  /usr/bin/plutil -remove CFBundleIconName "$info"
  /bin/mkdir "$tmp/market.iconset" "$res/assets"
  /bin/cp "$here"/../assets/{index.html,market.js,view.js,styles.css} "$res/assets/"
  /usr/bin/sips -s format png "$here/market.svg" --out "$tmp/icon.png" >/dev/null
  for size in 16 32 128 256 512; do
    base="$tmp/market.iconset/icon_${size}x${size}"
    /usr/bin/sips -Z "$size" "$tmp/icon.png" --out "$base.png" >/dev/null
    /usr/bin/sips -Z "$((size*2))" "$tmp/icon.png" --out "$base@2x.png" >/dev/null
  done
  /usr/bin/iconutil -c icns "$tmp/market.iconset" -o "$res/applet.icns"
  /usr/bin/codesign --force --sign - "$build"
  /usr/bin/codesign --verify --strict "$build"
  if [[ -d "$app" ]]; then
    /usr/bin/osascript -l JavaScript "$here/control.js" quit >/dev/null
    /bin/mv "$app" "$tmp/old.app"
  fi
  /bin/mv "$build" "$app"
  if [[ "$action" = install ]]; then print "$app"; exit 0; fi
fi
/usr/bin/osascript -l JavaScript "$here/control.js" "$action"

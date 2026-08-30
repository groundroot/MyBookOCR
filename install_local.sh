#!/bin/zsh
set -euo pipefail

export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin"

SOURCE_DIR="${0:A:h}"
INSTALL_DIR="${MILLIE_OCR_INSTALL_DIR:-$HOME/Library/Application Support/MillieOCR}"
DASHBOARD_LABEL="com.millieocr.dashboard"
DASHBOARD_PLIST="$HOME/Library/LaunchAgents/${DASHBOARD_LABEL}.plist"
RUNTIME_PYTHON="${MILLIE_OCR_DASHBOARD_PYTHON:-}"
CODE_ONLY_UPDATE="${MILLIE_OCR_CODE_ONLY_UPDATE:-0}"
APP_DIR="$HOME/Applications"
APP_PATH="$APP_DIR/마이북.app"
LEGACY_APP_PATH="$APP_DIR/밀리 OCR.app"
LAUNCHER_V1_MARKER="$APP_PATH/Contents/Resources/millie-ocr-stable-launcher-v1"
LAUNCHER_V2_MARKER="$APP_PATH/Contents/Resources/mybook-stable-launcher-v2"

if [[ -z "$RUNTIME_PYTHON" ]]; then
  for candidate in /opt/homebrew/bin/python3 /usr/local/bin/python3 /usr/bin/python3; do
    if [[ -x "$candidate" ]] && "$candidate" -c 'import plistlib' >/dev/null 2>&1; then
      RUNTIME_PYTHON="$candidate"
      break
    fi
  done
fi
if [[ ! -x "$RUNTIME_PYTHON" ]]; then
  printf '%s\n' 'Python 3 is required. Run: brew install python' >&2
  exit 10
fi
if ! "$RUNTIME_PYTHON" -c 'import plistlib'; then
  printf '%s\n' 'The selected Python cannot load its standard plist library.' >&2
  exit 10
fi

if [[ "$CODE_ONLY_UPDATE" == "1" ]]; then
  if [[ -d "$APP_PATH" ]]; then
    PRESERVED_APP_PATH="$APP_PATH"
  elif [[ -d "$LEGACY_APP_PATH" ]]; then
    PRESERVED_APP_PATH="$LEGACY_APP_PATH"
  else
    printf '%s\n' '설치된 마이북 앱을 찾지 못했습니다. 한 줄 설치 명령을 먼저 실행하세요.' >&2
    exit 13
  fi
  if ! /usr/bin/codesign --verify --deep "$PRESERVED_APP_PATH" >/dev/null 2>&1; then
    printf '%s\n' '기존 마이북 앱의 서명이 손상되어 코드만 업데이트할 수 없습니다.' >&2
    exit 11
  fi
fi

/bin/mkdir -p "$INSTALL_DIR" "$APP_DIR" "$HOME/Library/Logs" "$HOME/Library/LaunchAgents" "$HOME/.cache/millie-ocr"
for file in \
  run_millie_ocr.sh \
  status_store.py \
  resume_state.py \
  dashboard_server.py \
  dashboard.html \
  install_dashboard_agent.py \
  capture_millie_pages_stable.py \
  text_to_markdown.py \
  epub_layout.py \
  text_to_epub.py \
  install_surya_macos.sh \
  make_searchable_pdf.py \
  make_image_pdf.py \
  millie_native.applescript \
  Millie_OCR.applescript \
  Millie_OCR_Launcher.applescript \
  ocr_progress.py \
  setup_remote_dashboard.sh \
  Shortcut_Action.applescript \
  bootstrap_macos.sh \
  update_code_only.sh \
  uninstall_macos.sh \
  README.md; do
  /usr/bin/ditto "$SOURCE_DIR/$file" "$INSTALL_DIR/$file"
done
/bin/mkdir -p "$INSTALL_DIR/assets"
/usr/bin/ditto "$SOURCE_DIR/assets/MillieOCRIcon.png" "$INSTALL_DIR/assets/MillieOCRIcon.png"
/usr/bin/ditto "$SOURCE_DIR/assets/MillieOCR.icns" "$INSTALL_DIR/assets/MillieOCR.icns"

/bin/chmod 755 \
  "$INSTALL_DIR/run_millie_ocr.sh" \
  "$INSTALL_DIR/status_store.py" \
  "$INSTALL_DIR/resume_state.py" \
  "$INSTALL_DIR/dashboard_server.py" \
  "$INSTALL_DIR/install_dashboard_agent.py" \
  "$INSTALL_DIR/capture_millie_pages_stable.py" \
  "$INSTALL_DIR/text_to_markdown.py" \
  "$INSTALL_DIR/epub_layout.py" \
  "$INSTALL_DIR/text_to_epub.py" \
  "$INSTALL_DIR/install_surya_macos.sh" \
  "$INSTALL_DIR/make_searchable_pdf.py" \
  "$INSTALL_DIR/make_image_pdf.py" \
  "$INSTALL_DIR/ocr_progress.py" \
  "$INSTALL_DIR/setup_remote_dashboard.sh" \
  "$INSTALL_DIR/bootstrap_macos.sh" \
  "$INSTALL_DIR/update_code_only.sh" \
  "$INSTALL_DIR/uninstall_macos.sh"

/usr/bin/osacompile -o "$INSTALL_DIR/millie_native.scpt" "$INSTALL_DIR/millie_native.applescript"
/usr/bin/osacompile -o "$INSTALL_DIR/Millie_OCR.scpt" "$INSTALL_DIR/Millie_OCR.applescript"

install_dashboard() {
  "$RUNTIME_PYTHON" "$INSTALL_DIR/install_dashboard_agent.py" \
    --output "$DASHBOARD_PLIST" \
    --python "$RUNTIME_PYTHON" \
    --install-dir "$INSTALL_DIR" \
    --home "$HOME" \
    --port 8765
  local agent_domain="gui/$(/usr/bin/id -u)"
  if /bin/launchctl print "$agent_domain/$DASHBOARD_LABEL" >/dev/null 2>&1; then
    /bin/launchctl bootout "$agent_domain/$DASHBOARD_LABEL" >/dev/null 2>&1 || true
    # launchd can briefly retain the old service after bootout and return EIO
    # when the replacement is bootstrapped immediately.
    for attempt in {1..20}; do
      if ! /bin/launchctl print "$agent_domain/$DASHBOARD_LABEL" >/dev/null 2>&1; then
        break
      fi
      /bin/sleep 0.1
    done
  fi
  local bootstrap_succeeded=0
  for attempt in {1..10}; do
    if /bin/launchctl bootstrap "$agent_domain" "$DASHBOARD_PLIST" >/dev/null 2>&1; then
      bootstrap_succeeded=1
      break
    fi
    /bin/sleep 0.2
  done
  if [[ "$bootstrap_succeeded" != "1" ]]; then
    printf '%s\n' '대시보드 LaunchAgent를 등록하지 못했습니다.' >&2
    return 1
  fi
  # A cold Homebrew Python launch can take several seconds on some Macs.
  for attempt in {1..100}; do
    if /usr/bin/curl -fsS --max-time 0.4 http://127.0.0.1:8765/health >/dev/null 2>&1; then
      return 0
    fi
    /bin/sleep 0.1
  done
  printf '%s\n' '대시보드 시작을 확인하지 못했습니다.' >&2
  return 1
}

if [[ "$CODE_ONLY_UPDATE" == "1" ]]; then
  install_dashboard
  printf 'installed=%s\n' "$INSTALL_DIR"
  printf 'app=%s\n' "$PRESERVED_APP_PATH"
  printf '%s\n' 'app_action=untouched'
  printf '%s\n' 'permission_action=preserved'
  printf '%s\n' 'update_mode=code-only'
  exit 0
fi

APP_ACTION="preserved"
APP_NAME_ACTION="preserved"
if [[ ! -d "$APP_PATH" && -d "$LEGACY_APP_PATH" ]]; then
  /bin/mv "$LEGACY_APP_PATH" "$APP_PATH"
  APP_NAME_ACTION="renamed"
fi
APP_REBUILD_REASON=""
if [[ ! -d "$APP_PATH" ]]; then
  APP_REBUILD_REASON="new"
elif [[ "${MILLIE_OCR_FORCE_APP_REBUILD:-0}" == "1" ]]; then
  APP_REBUILD_REASON="forced"
elif [[ -f "$LAUNCHER_V1_MARKER" && ! -f "$LAUNCHER_V2_MARKER" ]]; then
  # The first lightweight launcher used an ambiguous POSIX-file coercion that
  # fails on some macOS versions. Repair only that known build; do not replace
  # older working full apps or an already-fixed launcher, so TCC permissions
  # remain stable for normal updates.
  APP_REBUILD_REASON="repair-v1"
fi
if [[ -n "$APP_REBUILD_REASON" ]]; then
  /usr/bin/osacompile -o "$APP_PATH" "$INSTALL_DIR/Millie_OCR_Launcher.applescript"
  /usr/bin/ditto "$INSTALL_DIR/assets/MillieOCR.icns" "$APP_PATH/Contents/Resources/MillieOCR.icns"
  /usr/libexec/PlistBuddy -c 'Delete :CFBundleIdentifier' "$APP_PATH/Contents/Info.plist" >/dev/null 2>&1 || true
  /usr/libexec/PlistBuddy -c 'Add :CFBundleIdentifier string com.groundroot.millieocr' "$APP_PATH/Contents/Info.plist"
  /usr/libexec/PlistBuddy -c 'Set :CFBundleIconFile MillieOCR' "$APP_PATH/Contents/Info.plist"
  /usr/libexec/PlistBuddy -c 'Delete :CFBundleIconName' "$APP_PATH/Contents/Info.plist" >/dev/null 2>&1 || true
  /bin/rm -f "$LAUNCHER_V1_MARKER"
  /usr/bin/touch "$LAUNCHER_V2_MARKER"
  SIGNING_IDENTITY="${MILLIE_OCR_SIGNING_IDENTITY:--}"
  /usr/bin/codesign --force --deep --sign "$SIGNING_IDENTITY" "$APP_PATH" >/dev/null
  if [[ "$APP_REBUILD_REASON" == "repair-v1" ]]; then
    APP_ACTION="repaired"
  else
    APP_ACTION="rebuilt"
  fi
else
  if ! /usr/bin/codesign --verify --deep "$APP_PATH" >/dev/null 2>&1; then
    printf '%s\n' '기존 마이북.app의 서명이 손상되었습니다. MILLIE_OCR_FORCE_APP_REBUILD=1로 다시 설치하세요.' >&2
    exit 11
  fi
fi
LSREGISTER="/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister"
if [[ -x "$LSREGISTER" ]]; then
  "$LSREGISTER" -f "$APP_PATH" >/dev/null 2>&1 || true
fi

PERMISSION_MARKER="$HOME/.cache/millie-ocr/permission-setup.request"
PERMISSION_RESULT="$HOME/.cache/millie-ocr/permission-setup.result"

run_permission_stage() {
  local permission_kind="$1"
  local permission_label="$2"
  local permission_result=""
  for attempt in {1..6}; do
    /usr/bin/printf '%s' "$permission_kind" > "$PERMISSION_MARKER"
    /bin/rm -f "$PERMISSION_RESULT"
    printf '\n[%s] 설정 화면에서 “마이북”을 켠 뒤 앱의 권한 확인 버튼을 누르세요.\n' "$permission_label"
    if ! /usr/bin/open -n -W "$APP_PATH"; then
      printf '마이북 권한 설정 앱을 실행하지 못했습니다.\n' >&2
      /bin/rm -f "$PERMISSION_MARKER" "$PERMISSION_RESULT"
      return 1
    fi
    if [[ -f "$PERMISSION_RESULT" ]]; then
      permission_result="$(/bin/cat "$PERMISSION_RESULT")"
    else
      permission_result="missing"
    fi
    case "$permission_result" in
      allowed)
        printf '[%s] 승인 확인 완료\n' "$permission_label"
        /bin/rm -f "$PERMISSION_MARKER" "$PERMISSION_RESULT"
        return 0
        ;;
      cancelled)
        printf '[%s] 사용자가 설치를 중단했습니다.\n' "$permission_label" >&2
        /bin/rm -f "$PERMISSION_MARKER" "$PERMISSION_RESULT"
        return 1
        ;;
      *)
        printf '[%s] 아직 승인되지 않았습니다. 설정을 다시 확인합니다. (%s/6)\n' "$permission_label" "$attempt"
        ;;
    esac
  done
  /bin/rm -f "$PERMISSION_MARKER" "$PERMISSION_RESULT"
  printf '[%s] 권한을 확인하지 못해 설치를 중단합니다.\n' "$permission_label" >&2
  return 1
}

PERMISSION_ACTION="preserved"
if [[ "${MILLIE_OCR_SKIP_PERMISSION_SETUP:-0}" != "1" && ( "$APP_ACTION" == "rebuilt" || "$APP_ACTION" == "repaired" || "${MILLIE_OCR_FORCE_PERMISSION_SETUP:-0}" == "1" ) ]]; then
  run_permission_stage accessibility "1/2 손쉬운 사용"
  run_permission_stage screen "2/2 화면 녹화"
  PERMISSION_ACTION="checked"
fi

install_dashboard
printf 'installed=%s\n' "$INSTALL_DIR"
printf 'app=%s\n' "$APP_PATH"
printf 'app_action=%s\n' "$APP_ACTION"
printf 'app_name_action=%s\n' "$APP_NAME_ACTION"
printf 'permission_action=%s\n' "$PERMISSION_ACTION"

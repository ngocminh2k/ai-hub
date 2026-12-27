#!/bin/bash
# Downloads the installer named in the release.json next to this file, checks its SHA-256, then opens it.
dir=

stop_setup() {
    [ -n "$dir" ] && rm -rf "$dir"
    echo "$1"
    echo "Chưa chạy gì trên máy này."
    if [ -t 0 ]; then read -r -p "Nhấn Enter để đóng cửa sổ." _; fi
    exit 1
}

json="$(cd "$(dirname "$0")" && pwd)/release.json"

# field <name>: the macos entry's value, empty when null. osascript is on every macOS, jq and python are not.
field() {
    osascript -l JavaScript -e 'function run(a) {
        var text = $.NSString.stringWithContentsOfFileEncodingError(a[0], 4, null).js
        return JSON.parse(text).macos[a[1]] || ""
    }' "$json" "$1"
}

url=$(field url) && sha=$(field sha256) ||
    stop_setup "Không đọc được release.json cạnh setup.command. Hãy giải nén cả file ZIP rồi chạy lại."
[ -n "$url" ] && [ -n "$sha" ] || stop_setup "Chưa có bản phát hành cho Mac."

case "$url" in
    https://*) proto="=https" ;;
    http://127.0.0.1*@*) stop_setup "Địa chỉ tải trong release.json không phải https: $url" ;;
    http://127.0.0.1[:/]*) proto="=http" ;;
    *) stop_setup "Địa chỉ tải trong release.json không phải https: $url" ;;
esac

dir=$(mktemp -d "${TMPDIR:-/tmp}/ai-hub.XXXXXX") || stop_setup "Không tạo được thư mục tạm."
file="$dir/AI-Hub.dmg"
echo "Đang tải AI Hub, xin chờ..."
curl --fail --location --globoff --progress-bar --proto "$proto" --proto-redir "=https" -o "$file" "$url" ||
    stop_setup "Không tải được bộ cài. Kiểm tra mạng rồi thử lại."
got=$(shasum -a 256 < "$file")
[ "${got%% *}" = "$(echo "$sha" | tr 'A-F' 'a-f')" ] ||
    stop_setup "Sai mã SHA-256: file tải về không đúng bản phát hành, đã xoá."
open "$file" || stop_setup "Không mở được bộ cài."
echo "Đã mở bộ cài AI Hub."

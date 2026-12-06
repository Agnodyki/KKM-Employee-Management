#!/bin/sh
set -eu

PROJECT_ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VERSION=${1:-}
case "$VERSION" in
    0.1.[0-9]*) ;;
    *)
        echo "Usage: $0 0.1.<run-number>" >&2
        exit 2
        ;;
esac

STAGE="$PROJECT_ROOT/build/deb-root"
OUTPUT="$PROJECT_ROOT/packaging/output"
APP_BUILD="$PROJECT_ROOT/dist/kkm-salary"

if [ ! -x "$APP_BUILD/kkm-salary" ]; then
    echo "PyInstaller output not found at $APP_BUILD/kkm-salary" >&2
    exit 1
fi
if [ ! -d "$PROJECT_ROOT/build/staticfiles" ]; then
    echo "Static files have not been collected." >&2
    exit 1
fi

rm -rf -- "$STAGE" "$OUTPUT"
install -d "$STAGE/DEBIAN" "$STAGE/opt/kkm-salary" \
    "$STAGE/usr/bin" "$STAGE/usr/share/applications" \
    "$STAGE/usr/lib/systemd/system" "$OUTPUT"
cp -a "$APP_BUILD/." "$STAGE/opt/kkm-salary/"
cp -a "$PROJECT_ROOT/build/staticfiles" "$STAGE/opt/kkm-salary/staticfiles"
install -m 0755 "$PROJECT_ROOT/packaging/debian/kkm-salary-cli" \
    "$STAGE/usr/bin/kkm-salary"
install -m 0644 "$PROJECT_ROOT/packaging/debian/kkm-salary.service" \
    "$STAGE/usr/lib/systemd/system/kkm-salary.service"
install -m 0644 "$PROJECT_ROOT/packaging/debian/kkm-salary-backup.service" \
    "$STAGE/usr/lib/systemd/system/kkm-salary-backup.service"
install -m 0644 "$PROJECT_ROOT/packaging/debian/kkm-salary-backup.timer" \
    "$STAGE/usr/lib/systemd/system/kkm-salary-backup.timer"
install -m 0644 "$PROJECT_ROOT/packaging/debian/kkm-salary.desktop" \
    "$STAGE/usr/share/applications/kkm-salary.desktop"
sed "s/@VERSION@/$VERSION/" "$PROJECT_ROOT/packaging/debian/control" \
    > "$STAGE/DEBIAN/control"
for maintainer_script in postinst preinst prerm postrm; do
    install -m 0755 \
        "$PROJECT_ROOT/packaging/debian/$maintainer_script" \
        "$STAGE/DEBIAN/$maintainer_script"
done

if find "$STAGE" -type f \( \
    -name '*.sqlite3' -o -name '*.db' -o -name '*.env' \
    -o -name '.env' -o -name '.venv' \
    \) -print -quit | grep -q .; then
    echo "Refusing to package a database, environment file, or virtual environment." >&2
    exit 1
fi
if find "$STAGE/etc" "$STAGE/var/lib" -type f -print -quit 2>/dev/null | grep -q .; then
    echo "Refusing to package files under /etc or /var/lib." >&2
    exit 1
fi

PACKAGE="$OUTPUT/kkm-salary_${VERSION}_amd64.deb"
dpkg-deb --root-owner-group --build "$STAGE" "$PACKAGE"

CONTENTS=$(mktemp)
trap 'rm -f "$CONTENTS"' EXIT
dpkg-deb --contents "$PACKAGE" > "$CONTENTS"
if grep -E '(^|/)([^/]*\.(sqlite3|db|env)|\.env|\.venv)(/|$)' "$CONTENTS"; then
    echo "The built package contains a forbidden database or environment file." >&2
    exit 1
fi
if grep -E '(^|[[:space:]])\./(etc|var/lib)/' "$CONTENTS"; then
    echo "The built package contains a file under /etc or /var/lib." >&2
    exit 1
fi

echo "Package metadata:"
dpkg-deb --field "$PACKAGE" Package Version Architecture Depends
echo "Package file list:"
dpkg-deb --contents "$PACKAGE"
echo "Package size:"
du -h "$PACKAGE"

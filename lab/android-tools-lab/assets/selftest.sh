#!/usr/bin/env bash
# Functional self-test of the packaged tools, run by ToolsLabActivity inside the app's UID and SELinux domain.
# Prints one line per check: RESULT<TAB>group<TAB>name<TAB>PASS|FAIL<TAB>seconds<TAB>detail
# Usage: selftest.sh [group ...]   (groups: platform base python documents media)
set -u
cd "${LAB_WORK:-$PWD}" || exit 1
GROUPS_WANTED=" ${*:-platform base python documents media} "
GROUPS_WANTED=" platform${GROUPS_WANTED}"

t() {  # t group name 'bash snippet'
  local group=$1 name=$2 code=$3 start end out rc
  [[ $GROUPS_WANTED == *" $group "* ]] || return 0
  mkdir -p "t-$name" && pushd "t-$name" >/dev/null || return
  start=$(date +%s.%N)
  out=$(timeout 180 bash -c "set -eo pipefail; $code" 2>&1); rc=$?
  end=$(date +%s.%N)
  popd >/dev/null
  out=${out//$'\n'/ | }; out=${out//$'\t'/ }
  printf 'RESULT\t%s\t%s\t%s\t%.1f\t%s\n' "$group" "$name" "$([[ $rc == 0 ]] && echo PASS || echo "FAIL($rc)")" \
    "$(echo "$end - $start" | bc 2>/dev/null || echo 0)" "${out:0:300}"
}

# Minimal valid one-page PDF with the text "Hello PDF" (ASCII only, so ${#} counts bytes).
make_pdf() {
  local objects=('<< /Type /Catalog /Pages 2 0 R >>' '<< /Type /Pages /Kids [3 0 R] /Count 1 >>'
    '<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 144] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>'
    $'<< /Length 39 >>\nstream\nBT /F1 24 Tf 40 60 Td (Hello PDF) Tj ET\nendstream'
    '<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>')
  local body=$'%PDF-1.4\n' offsets=() i
  for i in "${!objects[@]}"; do offsets+=(${#body}); body+="$((i + 1)) 0 obj"$'\n'"${objects[$i]}"$'\nendobj\n'; done
  local xref=${#body}
  body+=$'xref\n0 6\n0000000000 65535 f \n'
  for i in "${offsets[@]}"; do body+=$(printf '%010d 00000 n ' "$i")$'\n'; done
  body+=$'trailer\n<< /Size 6 /Root 1 0 R >>\nstartxref\n'"$xref"$'\n%%EOF\n'
  printf '%s' "$body" > "$1"
}
export -f make_pdf

echo "uname: $(uname -a)"; echo "android: $(getprop ro.build.version.release) sdk $(getprop ro.build.version.sdk) page $(getconf PAGESIZE)"

# ---- platform: what Android allows for files in app storage (agents write scripts and download binaries)
# Without the exec shim (what Android itself allows): these two must be refused.
t platform raw_script_refused 'printf "#!/system/bin/sh\necho ok\n" > s.sh; chmod 700 s.sh; ! env -u LD_PRELOAD bash -c ./s.sh'
t platform raw_elf_copy_refused 'cp -L "$USR/bin/jq" ./jq-copy; chmod 700 jq-copy; ! env -u LD_PRELOAD bash -c "./jq-copy --version"'
t platform raw_elf_copy_via_linker64 'cp -L "$USR/bin/jq" ./jq-copy; env -u LD_PRELOAD /system/bin/linker64 "$PWD/jq-copy" --version'
t platform script_via_interpreter 'printf "echo ok\n" > s.sh; [[ $(bash s.sh) == ok ]]'
# With the shim (the environment harnesses would get).
t platform script_in_app_storage 'printf "#!/system/bin/sh\necho ok\n" > s.sh; chmod 700 s.sh; [[ $(./s.sh) == ok ]]'
t platform script_usr_bin_env 'printf "#!/usr/bin/env bash\necho \$BASH_VERSION\n" > s.sh; chmod 700 s.sh; ./s.sh | grep -q "^5"'
t platform elf_copy_exec 'cp -L "$USR/bin/jq" ./jq-copy; chmod 700 jq-copy; ./jq-copy --version'
t platform termux_path_exec '/data/data/com.termux/files/usr/bin/jq --version'
t platform shim_long_prefix_fails_cleanly 'set +e; out=$(EXEC_COMPAT_PREFIX=$(head -c 4094 /dev/zero | tr "\\0" a) bash -c "/data/data/com.termux/files/usr/bin/jq --version" 2>&1); rc=$?; echo "rc=$rc ${out: -60}"; [[ $rc == 126 && $out == *"name too long"* ]]'
t platform execvp_empty_path_components 'cp -L "$USR/bin/jq" ./jqx; chmod 700 jqx; PATH=":/system/bin" env jqx --version && PATH="/system/bin:" env jqx --version && PATH="/system/bin::$USR/bin" env jqx --version'
t platform git_shell_alias 'git -c alias.hi="!echo hi" hi | grep -qx hi'
t platform packaged_elf_via_symlink '"$USR/bin/jq" --version'
t platform tmpdir_writable 'echo x > "$TMPDIR/probe" && rm "$TMPDIR/probe"'

# ---- base: proposed for the base app
t base bash '[[ $((2**10)) == 1024 ]]; a=(x y z); [[ ${#a[@]} == 3 ]]; bash --version | head -1'
t base ripgrep 'printf "alpha\nbeta\n" > f.txt; rg -n beta f.txt | grep -q "^2:beta"; rg --version | head -1'
t base fd 'mkdir -p d/e; touch d/e/x.md; fd -e md . d | grep -q x.md'
t base tree 'mkdir -p d/e; touch d/e/x.md; tree d | grep -q x.md'
t base file 'echo hi | gzip > a.gz; file -b --mime-type a.gz | grep -q gzip; echo x > f; zip -q z.zip f; file -b --mime-type z.zip | grep -q zip'
t base jq '[[ $(echo "{\"a\":[1,2,3]}" | jq ".a|add") == 6 ]]'
t base yq '[[ $(printf "a:\n  b: 3\n" | yq ".a.b") == 3 ]]'
t base sqlite3 '[[ $(sqlite3 db "create table t(x); insert into t values(1),(2); select sum(x) from t;") == 3 ]]'
t base gawk_awk '[[ $(printf "1\n2\n3\n" | awk "{s+=\$1} END{print s}") == 6 ]]; awk --version | head -1 | grep -q GNU'
t base sed '[[ $(echo hello | sed -E "s/(l+)/[\1]/") == "he[ll]o" ]]; echo abc > f; sed -i "s/b/B/" f; [[ $(cat f) == aBc ]]; sed --version | head -1 | grep -q GNU'
t base grep 'echo foo123 | grep -qP "\d+"; grep --version | head -1 | grep -q GNU'
t base find_xargs 'mkdir -p d/e; touch d/e/x.md; [[ $(find d -name "*.md" -print0 | xargs -0 -n1 basename) == x.md ]]; find --version | head -1 | grep -q GNU'
t base diff_patch 'printf "a\nb\nc\n" > o; printf "a\nB\nc\n" > n; diff -u o n > p.diff || true; patch o < p.diff; cmp o n'
t base tar_gzip_xz_zstd 'mkdir -p d; echo x > d/f; tar czf t.tgz d; tar tzf t.tgz | grep -q d/f; tar cJf t.txz d; xz -t t.txz; tar --zstd -cf t.tzst d; zstd -t t.tzst; gzip -t t.tgz'
t base zip_unzip 'mkdir -p d; echo x > d/f; zip -qr z.zip d; unzip -l z.zip | grep -q d/f; rm -r d; unzip -q z.zip; [[ $(cat d/f) == x ]]'
t base gunzip_script 'echo hi | gzip > s.gz; gunzip s.gz; [[ $(cat s) == hi ]]'
t base coreutils '[[ $(printf "1.10\n1.9\n" | sort -V | tail -1) == 1.10 ]]; [[ $(date -u -d "2026-01-01 +1 day" +%F) == 2026-01-02 ]]; echo -n x | sha256sum | grep -q ^2d711642; ls --version | head -1 | grep -q GNU'
t base bc '[[ $(echo "2^64" | bc) == 18446744073709551616 ]]'
t base curl_https 'curl -fsS https://api.github.com/zen | grep -q .'
t base wget_https 'wget -qO- https://api.github.com/zen | grep -q .'
t base git_local 'git init -q r; cd r; git config user.email a@b; git config user.name t; echo x > f; git add f; git commit -qm one; [[ $(git log --oneline | wc -l) == 1 ]]'
t base git_clone_https 'git clone -q --depth 1 https://github.com/sindresorhus/escape-string-regexp r; [[ -f r/index.js ]]'

# ---- python: optional "Python + documents" download
t python python_version 'python3 -c "import sys; print(sys.version); assert sys.version_info[:2]==(3,14)"'
t python stdlib_native 'python3 -c "import sqlite3,ssl,json,zlib,bz2,lzma,ctypes,hashlib,decimal,uuid,csv,_ctypes,readline,curses; print(ssl.OPENSSL_VERSION)"'
# Isolated mode ignores PYTHONHOME and PYTHONDONTWRITEBYTECODE: usr/pyvenv.cfg must still lead Python to its standard
# library, and the __pycache__ blockers must keep it from writing bytecode into the shared tree (backlog §20).
t python isolated_mode 'for f in -I -E; do python3 $f -c "import encodings, json, csv, sqlite3, numpy, sys, os; r = os.path.realpath; print(\"$f\", sys.prefix, sys.base_prefix); assert sys.prefix == sys.base_prefix and r(sys.prefix) == r(\"$USR\")"; done; left=$(find "$USR/lib" -name __pycache__ -type d | head -3); echo "bytecode dirs: ${left:-none}"; [ -z "$left" ]'
t python zoneinfo 'python3 -c "from zoneinfo import ZoneInfo; import datetime; print(datetime.datetime(2026,7,1,tzinfo=ZoneInfo(\"Europe/Belgrade\")).utcoffset())"'
t python https_urllib 'python3 -c "import urllib.request; print(urllib.request.urlopen(\"https://api.github.com/zen\", timeout=30).status)"'
t python requests 'python3 -c "import requests; r=requests.get(\"https://api.github.com/zen\", timeout=30); print(r.status_code); assert r.ok"'
t python dlopen_app_storage 'cp -L "$LAB_NATIVE_DIR/libonig.so" ./libcopy.so 2>/dev/null || cp -L "$(ls $LAB_NATIVE_DIR/lib*.so | head -1)" ./libcopy.so; python3 -c "import ctypes,os; ctypes.CDLL(os.path.abspath(\"libcopy.so\"))"'
t python numpy 'python3 -c "import numpy as np; a=np.array([[2.,0],[0,4]]); assert np.allclose(np.linalg.inv(a)@a, np.eye(2)); print(np.__version__)"'
t python pillow 'python3 -c "
from PIL import Image, ImageDraw
im=Image.new(\"RGB\",(64,48),\"red\"); ImageDraw.Draw(im).rectangle([4,4,20,20],fill=\"blue\")
for f in (\"png\",\"jpeg\",\"webp\"): im.resize((32,24)).save(\"o.\"+f, f)
assert Image.open(\"o.webp\").size==(32,24); import PIL; print(PIL.__version__)"'
t python lxml 'python3 -c "from lxml import etree; assert etree.fromstring(b\"<a><b>1</b></a>\").findtext(\"b\")==\"1\""'
t python cffi 'python3 -c "
import cffi; ffi=cffi.FFI(); ffi.cdef(\"size_t strlen(const char *);\"); c=ffi.dlopen(\"libc.so\")
assert c.strlen(b\"hello\")==5; print(cffi.__version__)"'
t python cryptography_fernet 'python3 -c "
import cryptography; from cryptography.fernet import Fernet
f=Fernet(Fernet.generate_key()); token=f.encrypt(b\"secret\"); assert f.decrypt(token)==b\"secret\"
from cryptography.hazmat.decrepit.ciphers.algorithms import ARC4; from cryptography.hazmat.primitives.ciphers import Cipher
assert Cipher(ARC4(bytes([1,2,3,4,5])), None).encryptor().update(bytes(16)).hex()==\"b2396305f03dc027ccc3524a0a1118a8\"  # RFC 6229; legacy provider
print(cryptography.__version__)" 2>&1 | tee out.txt; ! grep -q "legacy provider failed" out.txt'
t python pypdf_aes 'make_pdf h.pdf; python3 -c "
import pypdf
w=pypdf.PdfWriter(clone_from=pypdf.PdfReader(\"h.pdf\", strict=False)); w.encrypt(\"pw\", algorithm=\"AES-256\"); w.write(\"e.pdf\")
assert b\"/AESV3\" in open(\"e.pdf\",\"rb\").read()
r=pypdf.PdfReader(\"e.pdf\"); assert r.is_encrypted and r.decrypt(\"pw\")>0; t=r.pages[0].extract_text(); print(t); assert \"Hello\" in t"'
t python pandas 'printf "region,amount\nnorth,10\nsouth,5\nnorth,7\n" > s.csv; python3 -c "
import pandas as pd
g=pd.read_csv(\"s.csv\").groupby(\"region\", as_index=False)[\"amount\"].sum()
assert dict(zip(g.region, g.amount))=={\"north\":17,\"south\":5}, g
g.to_excel(\"g.xlsx\", index=False, engine=\"openpyxl\"); b=pd.read_excel(\"g.xlsx\", engine=\"openpyxl\")
assert b.equals(g), b; print(pd.__version__)"'
t python scipy 'python3 -c "
import numpy as np, scipy; from scipy.optimize import minimize; from scipy.stats import norm
r=minimize(lambda x: (x[0]-3)**2+(x[1]+1)**2+2, [0.,0.]); assert r.success and np.allclose(r.x,[3,-1],atol=1e-4), r
assert abs(norm.cdf(1.96)-0.9750021048517795)<1e-9; print(scipy.__version__, r.x)"'
t python matplotlib 'python3 -c "
import os, matplotlib, matplotlib.pyplot as plt
assert matplotlib.get_backend().lower()==\"agg\"; assert os.path.samefile(matplotlib.get_cachedir(), os.environ[\"MPLCONFIGDIR\"])
fig, ax=plt.subplots(figsize=(4,3), dpi=100); ax.plot([1,2,3],[1,4,9], label=\"y\"); ax.set_title(\"Growth\"); ax.legend()
fig.savefig(\"c.png\"); fig.savefig(\"c.pdf\")
from PIL import Image; im=Image.open(\"c.png\"); assert im.size==(400,300), im.size
assert im.convert(\"L\").getextrema()[0]<100 and len(im.getcolors(1<<20))>20, \"blank image\"
import pypdf; r=pypdf.PdfReader(\"c.pdf\"); assert len(r.pages)==1 and [float(v) for v in r.pages[0].mediabox[2:]]==[288.0,216.0]
print(matplotlib.__version__)"'
t python bs4 'python3 -c "from bs4 import BeautifulSoup; assert BeautifulSoup(\"<a href=\\\"/x\\\">y</a>\",\"lxml\").a[\"href\"]==\"/x\""'
t python paper_docx 'python3 -m paper_docx_doctor >/dev/null; python3 -c "
import docx
from docx.package import compare
d=docx.Document(); d.add_heading(\"Report\",1); t=d.add_table(rows=2,cols=2); t.cell(0,0).text=\"a\"; d.add_paragraph(\"Payment is due within thirty calendar days.\"); d.save(\"a.docx\")
d=docx.Document(\"a.docx\"); d.paragraphs[-1].text=\"Payment is due within thirty business days.\"; d.save(\"b.docx\")
r=compare(\"a.docx\",\"b.docx\",author=\"lab\"); r.document.save(\"redline.docx\"); print(\"revisions\", r.revision_count); assert r.revision_count>0"'
t python paper_xlsx 'python3 -m paper_xlsx_doctor >/dev/null; python3 -c "
import openpyxl
wb=openpyxl.Workbook(); ws=wb.active; ws.append([\"x\",\"y\"]); ws.append([1,2]); ws[\"C2\"]=\"=A2+B2\"; wb.save(\"a.xlsx\")
assert openpyxl.load_workbook(\"a.xlsx\").active[\"B2\"].value==2"'
t python paper_pptx 'python3 -m paper_pptx_doctor >/dev/null; python3 -c "
from pptx import Presentation
p=Presentation(); s=p.slides.add_slide(p.slide_layouts[1]); s.shapes.title.text=\"Hi\"; p.save(\"a.pptx\")
assert Presentation(\"a.pptx\").slides[0].shapes.title.text==\"Hi\""'
t python pypdf 'make_pdf h.pdf; python3 -c "
import pypdf; t=pypdf.PdfReader(\"h.pdf\", strict=False).pages[0].extract_text(); print(t); assert \"Hello\" in t"'
t python fpdf2 'python3 -c "
from fpdf import FPDF
p=FPDF(); p.add_page(); p.set_font(\"helvetica\", size=16); p.cell(text=\"Invoice 4711\"); p.output(\"f.pdf\")
import pypdf; t=pypdf.PdfReader(\"f.pdf\").pages[0].extract_text(); print(t); assert \"Invoice 4711\" in t"'
t python markdown_tabulate_dateutil 'python3 -c "
import markdown,tabulate,dateutil.parser
assert \"<h1>\" in markdown.markdown(\"# Hi\"); assert \"a\" in tabulate.tabulate([[1]],headers=[\"a\"]); print(dateutil.parser.parse(\"2026-10-16T10:00Z\"))"'
t python pip_install_pure 'python3 -m pip --version; python3 -m pip install -q --no-deps --target ./pt tomli; PYTHONPATH=./pt python3 -c "import tomli; print(tomli.loads(\"a=1\"))"'
t python subprocess_shell 'python3 -c "import subprocess; r=subprocess.run(\"echo hi | tr a-z A-Z\", shell=True, capture_output=True, text=True); print(r.stdout, r.stderr); assert r.stdout.strip()==\"HI\""'
t python script_usr_bin_env_python 'printf "#!/usr/bin/env python3\nprint(6*7)\n" > p.py; chmod 700 p.py; [[ $(./p.py) == 42 ]]'
t python venv 'python3 -m venv --without-pip v && v/bin/python -c "import sys; print(sys.prefix)"'

# ---- documents
t documents pandoc_md_docx_html 'printf "# Title\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\n- one\n- two\n\nČćžš Ελληνικά 日本語\n" > in.md
  pandoc in.md -o out.docx; unzip -p out.docx word/document.xml | grep -q "Title"; pandoc in.md -s -o out.html; grep -q "<table" out.html
  pandoc out.docx -t markdown | grep -q "Title"; pandoc in.md -o out.pptx; pandoc --version | head -1'
t documents pandoc_to_pdf_typst 'printf "# Quarterly report\n\nRevenue grew **12%%**.\n\n| a | b |\n|---|---|\n| 1 | 2 |\n\nČćžš Ελληνικά\n" > in.md
  pandoc in.md --pdf-engine=typst -o out.pdf; pdftotext out.pdf - | grep -q "Quarterly report"
  pandoc in.md -o in.docx; pandoc in.docx --pdf-engine=typst -o from-docx.pdf; pdftotext from-docx.pdf - | grep -q "Revenue grew"; typst --version'
t documents pdftotext_pdfinfo 'make_pdf h.pdf; pdftotext h.pdf - | grep -q "Hello PDF"; pdfinfo h.pdf | grep -q "Pages: *1"'
t documents pdftoppm 'make_pdf h.pdf; pdftoppm -png -r 50 h.pdf pg; ls pg*.png'
t documents qpdf 'make_pdf h.pdf; qpdf h.pdf fixed.pdf || [[ $? == 3 ]]; qpdf --check fixed.pdf >/dev/null || [[ $? == 3 ]]; qpdf --linearize fixed.pdf lin.pdf || [[ $? == 3 ]]; [[ -s lin.pdf ]]'

# ---- media
t media ffmpeg_audio 'ffmpeg -v error -f lavfi -i sine=frequency=440:duration=1 tone.wav; ffmpeg -v error -i tone.wav -c:a libmp3lame tone.mp3; ffmpeg -v error -i tone.wav -c:a libopus tone.opus; ffprobe -v error -show_entries format=duration -of csv=p=0 tone.mp3'
t media ffmpeg_video 'ffmpeg -v error -f lavfi -i testsrc=size=160x120:rate=10:duration=1 -c:v libx264 -pix_fmt yuv420p v.mp4; ffmpeg -v error -i v.mp4 -c:v libvpx-vp9 -b:v 100k v.webm; ffprobe -v error -select_streams v -show_entries stream=codec_name,width -of csv=p=0 v.webm | grep -q vp9'
t media ffmpeg_frames 'ffmpeg -v error -f lavfi -i testsrc=size=160x120:rate=5:duration=1 f%02d.png; ls f01.png'
# On Android 11 (API 30), FFmpeg's h264_mediacodec decoder aborts without a registered JVM even with -ndk_codec 1; gate hw decode on API >= 31.
t media ffmpeg_mediacodec 'ffmpeg -hide_banner -encoders 2>/dev/null | grep -q h264_mediacodec; ffmpeg -hide_banner -decoders 2>/dev/null | grep -q h264_mediacodec; ffmpeg -v error -y -f lavfi -i testsrc=size=640x360:rate=30:duration=1 -c:v h264_mediacodec -b:v 2M -pix_fmt yuv420p mc.mp4; [[ $(ffprobe -v error -count_packets -select_streams v:0 -show_entries stream=nb_read_packets -of csv=p=0 mc.mp4) -gt 0 ]]; sdk=$(/system/bin/getprop ro.build.version.sdk 2>/dev/null || echo 0); if [[ "$sdk" -ge 31 ]]; then ffmpeg -v error -y -c:v h264_mediacodec -i mc.mp4 -f null -; else ffmpeg -v error -y -i mc.mp4 -f null -; fi'
t media imagemagick 'magick -size 64x64 xc:red r.png; magick r.png -resize 32x32 r.webp; magick r.png r.jpg; [[ $(magick identify -format "%wx%h" r.webp) == 32x32 ]]; magick -version | head -1'
t media imagemagick_text_font 'magick -size 220x50 xc:white -font /system/fonts/Roboto-Regular.ttf -pointsize 20 -draw "text 10,30 \"Hello\"" t.png; [[ -s t.png ]]'
t media imagemagick_pdf 'magick -size 64x64 xc:blue b.png; magick b.png b.pdf; [[ -s b.pdf ]]'

echo "DONE"

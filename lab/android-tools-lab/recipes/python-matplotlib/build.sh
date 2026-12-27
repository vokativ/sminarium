# Termux recipe written for this lab (matplotlib is not packaged by Termux or TUR).
# Modelled on termux-packages' python-contourpy and TUR's python-pandas (meson-python, wheel cross file).
# Built with recipes/build.sh; termux-packages commit and builder image are recorded in recipes/README.md.
TERMUX_PKG_HOMEPAGE=https://matplotlib.org/
TERMUX_PKG_DESCRIPTION="Comprehensive library for creating static, animated, and interactive visualizations in Python"
TERMUX_PKG_LICENSE="custom"
TERMUX_PKG_LICENSE_FILE="LICENSE/LICENSE"
TERMUX_PKG_MAINTAINER="phone-based-agent tools lab"
TERMUX_PKG_VERSION="3.11.2"
TERMUX_PKG_SRCURL=https://files.pythonhosted.org/packages/source/m/matplotlib/matplotlib-${TERMUX_PKG_VERSION}.tar.gz
TERMUX_PKG_SHA256=cec596316640f2b394b8f0daa0ea61a8eae82d017b620b9f202befb972a59ea4
# System FreeType, libraqm and Qhull from Termux main instead of matplotlib's bundled downloads.
# Python-level runtime dependencies (cycler, pyparsing, packaging, fonttools, dateutil) ship as PyPI wheels.
TERMUX_PKG_DEPENDS="freetype, libc++, libraqm, python, python-contourpy, python-kiwisolver, python-numpy, python-pillow, python-pip, qhull"
TERMUX_PKG_BUILD_DEPENDS="pybind11"
TERMUX_PKG_PYTHON_COMMON_BUILD_DEPS="wheel, 'meson-python>=0.13.2,!=0.17.*', build, 'setuptools_scm>=7,<10', 'setuptools>=64'"
TERMUX_MESON_WHEEL_CROSSFILE="$TERMUX_PKG_TMPDIR/wheel-cross-file.txt"
# Agg only: no GUI toolkit on Android (the lab also sets MPLBACKEND=Agg).
TERMUX_PKG_EXTRA_CONFIGURE_ARGS="
--cross-file $TERMUX_MESON_WHEEL_CROSSFILE
-Dsystem-freetype=true
-Dsystem-libraqm=true
-Dsystem-qhull=true
-Dmacosx=false
-DrcParams-backend=Agg
"

termux_step_pre_configure() {
	LDFLAGS+=" -Wl,-z,max-page-size=16384"
}

termux_step_configure() {
	termux_setup_meson

	cp -f $TERMUX_MESON_CROSSFILE $TERMUX_MESON_WHEEL_CROSSFILE
	sed -i 's|^\(\[binaries\]\)$|\1\npython = '\'$(command -v python)\''|g' \
		$TERMUX_MESON_WHEEL_CROSSFILE

	(unset PYTHONPATH && termux_step_configure_meson)
}

termux_step_make() {
	pushd $TERMUX_PKG_SRCDIR
	PYTHONPATH= python -m build -w -n -x --config-setting builddir=$TERMUX_PKG_BUILDDIR .
	popd
}

termux_step_make_install() {
	local _pyv="${TERMUX_PYTHON_VERSION/./}"
	local _whl="matplotlib-$TERMUX_PKG_VERSION-cp$_pyv-cp$_pyv-android_$TERMUX_ARCH.whl"
	pip install --force-reinstall --no-deps --prefix=$TERMUX_PREFIX $TERMUX_PKG_SRCDIR/dist/$_whl
}

# Termux recipe written for this lab (cffi is not packaged by Termux or TUR).
# Built with recipes/build.sh; termux-packages commit and builder image are recorded in recipes/README.md.
TERMUX_PKG_HOMEPAGE=https://cffi.readthedocs.io/
TERMUX_PKG_DESCRIPTION="C Foreign Function Interface for Python"
TERMUX_PKG_LICENSE="MIT"
TERMUX_PKG_LICENSE_FILE="LICENSE"
TERMUX_PKG_MAINTAINER="phone-based-agent tools lab"
TERMUX_PKG_VERSION="2.1.1"
TERMUX_PKG_SRCURL=https://files.pythonhosted.org/packages/source/c/cffi/cffi-${TERMUX_PKG_VERSION}.tar.gz
TERMUX_PKG_SHA256=dd31f52ea1086513bb9df30f8fcee9b8918323ae067a3d5b78bc826a000712be
TERMUX_PKG_DEPENDS="libffi, python, python-pip"
TERMUX_PKG_PYTHON_COMMON_BUILD_DEPS="build, setuptools, wheel"
# pycparser (pure Python) is the only runtime dependency; the lab ships it as a PyPI wheel.
TERMUX_PKG_PYTHON_TARGET_DEPS="pycparser"

termux_step_pre_configure() {
	LDFLAGS+=" -Wl,-z,max-page-size=16384"
}

termux_step_make() {
	PYTHONPATH='' python -m build -w -n -x "$TERMUX_PKG_SRCDIR"
}

termux_step_make_install() {
	local _pyver="${TERMUX_PYTHON_VERSION//./}"
	local _wheel="cffi-${TERMUX_PKG_VERSION}-cp${_pyver}-cp${_pyver}-android_${TERMUX_ARCH}.whl"
	pip install --force-reinstall --no-deps --prefix="$TERMUX_PREFIX" "$TERMUX_PKG_SRCDIR/dist/${_wheel}"
}

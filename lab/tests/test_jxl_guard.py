"""Unit tests for the toolset's unversioned libjxl.so collision guard (backlog §62)."""
import importlib.util
import pathlib
import unittest

BUILD = pathlib.Path(__file__).resolve().parents[1] / "android-tools-lab" / "build.py"
spec = importlib.util.spec_from_file_location("tools_build_guard", BUILD)
mod = importlib.util.module_from_spec(spec)
spec.loader.exec_module(mod)


class JxlCollisionGuardTest(unittest.TestCase):
    def test_unversioned_libjxl_with_libandroid_is_refused(self):
        with self.assertRaisesRegex(ValueError, "libjxl.so"):
            mod.check_jxl_collision({"libjxl.so": "libjxl.so"}, {"libavcodec.so": ["libandroid.so", "libjxl.so"]})

    def test_versioned_libjxl_with_libandroid_is_allowed(self):
        mod.check_jxl_collision({"libjxl.so.0.13": "libjxl_0_13.so"}, {"libavcodec.so": ["libandroid.so", "libjxl.so.0.13"]})

    def test_unversioned_libjxl_without_colliding_android_lib_is_allowed(self):
        mod.check_jxl_collision({"libjxl.so": "libjxl.so"}, {"libmagick.so": ["libc.so", "libmediandk.so", "libvulkan.so"]})


if __name__ == "__main__":
    unittest.main()

"""CD Ripper Studio.

Version = BASE + build number. The build number is written by the GitHub build (it goes up by one
on every build), so every exe has its own version: in the file name, the window title and "정보"."""
BASE_VERSION = "1.0"
try:
    from ._build import BUILD          # written by .github/workflows/build-windows.yml
except ImportError:
    BUILD = 0
__version__ = f"{BASE_VERSION}.{BUILD}" if BUILD else f"{BASE_VERSION}.dev"

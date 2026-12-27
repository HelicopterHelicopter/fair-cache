"""A missing compiler should still leave the Python fallback usable."""

import sys

from setuptools import Extension, setup

extensions = []
if sys.implementation.name == "cpython":
    extensions.append(Extension("fair_cache._native", ["fair_cache/_native.c"], optional=True))
setup(ext_modules=extensions)

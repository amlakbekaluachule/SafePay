"""Pytest configuration for the SafePay backend test suite.

The backend package is imported as ``app.*`` with ``backend/`` on the path,
matching how uvicorn is launched in the Dockerfile.
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
os.environ.setdefault("WARM_MODEL_ON_STARTUP", "false")

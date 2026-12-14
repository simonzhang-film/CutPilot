"""Keep the original Streamlit entry point working with the macOS workspace."""
from pathlib import Path
import runpy

runpy.run_path(str(Path(__file__).with_name("app_latest.py")), run_name="__main__")

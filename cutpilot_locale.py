"""Format the existing workbench strings without changing persisted project values."""
import json
from functools import lru_cache
from pathlib import Path

import streamlit as st


@lru_cache(maxsize=1)
def _english():
    with Path(__file__).with_name("assets").joinpath("en.json").open(encoding="utf-8") as file:
        return json.load(file)


def ui(message, *args):
    if st.session_state.get("workbench_language") == "en":
        message = _english().get(message, message)
    return message.format(*args) if args else message

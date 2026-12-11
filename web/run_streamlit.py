import asyncio
import runpy
import sys


if __name__ == "__main__":
    # Work around CPython #93821 in the Windows Streamlit listener.
    if sys.platform == "win32" and hasattr(asyncio, "WindowsSelectorEventLoopPolicy"):
        asyncio.set_event_loop_policy(asyncio.WindowsSelectorEventLoopPolicy())
    runpy.run_module("streamlit", run_name="__main__", alter_sys=True)

"""
The web interface: `uv run studio.py`, then open http://127.0.0.1:8765.

The screens must be built once first (and after changing them): `npm --prefix web install` and
`npm --prefix web run build`.
"""
import argparse
import os

import uvicorn


def main():
    parser = argparse.ArgumentParser(description="Vox Classica Studio")
    parser.add_argument("--port", type=int, default=int(os.getenv("STUDIO_PORT", "8765")))
    args = parser.parse_args()
    os.chdir(os.path.dirname(os.path.abspath(__file__)))
    if not os.path.isdir("web/dist"):
        print("The screens are not built yet: npm --prefix web install; npm --prefix web run build")
    # 127.0.0.1 only: there is no login
    uvicorn.run("src.studio.app:app", host="127.0.0.1", port=args.port, log_level="warning",
                timeout_graceful_shutdown=2)


if __name__ == "__main__":
    main()

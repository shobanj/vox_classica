"""
Where a story's files live. The command line uses data/. The web interface runs each job with STUDIO_DATA set to the
project's own folder (data/studio/<id>), so projects cannot change one another's files.

Downloaded libraries that every story can share (data/voices/voices.db and its clips, data/sounds) do not move.
"""
import os

DATA = os.getenv("STUDIO_DATA", "data").replace("\\", "/").rstrip("/")

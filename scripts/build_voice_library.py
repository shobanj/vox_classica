"""
One-time setup for the Common Voice voice library (see src/audio/voice_matcher.py).

Downloads validated.tsv + clip_durations.tsv from VOICE_SOURCE (.env, e.g.
http://192.168.68.64/www/voices/cv-corpus-27.0-2026-09-11/en), loads the labelled, single-accent
clips into SQLite (data/voices/voices.db) and deletes the TSVs. Clips themselves are NOT bulk
downloaded: the matcher fetches only the voices chosen for a story, on demand.

Usage:  uv run --with pandas python scripts/build_voice_library.py
"""
import os, sys
import pandas as pd

OUT = "data/voices"
META = os.path.join(OUT, "meta")

# Our accent label -> regex on Common Voice `accents` (ordered; a speaker must match exactly one group).
ACCENT_GROUPS = {
    "indian": "India and South Asia|South Indian|Indian",
    "american": "United States English",
    "british": "England English",
    "scottish": "Scottish",
    "irish": "Irish",
    "welsh": "Welsh",
    "australian": "Australian",
    "canadian": "Canadian",
    "new_zealand": "New Zealand",
    "south_african": "Southern African",
    "german": "German English",
}
AGE_ORDER = ["teens", "twenties", "thirties", "fourties", "fifties", "sixties", "seventies"]


def voice_source() -> str:
    from dotenv import load_dotenv
    load_dotenv()
    src = os.getenv("VOICE_SOURCE", "").rstrip("/")
    if not src:
        sys.exit("VOICE_SOURCE is not set in .env (base URL of the Common Voice 'en' folder)")
    return src


def ensure_meta(src: str):
    """Download the two metadata TSVs once (streamed; validated.tsv is ~600 MB)."""
    import httpx
    os.makedirs(META, exist_ok=True)
    for name in ("validated.tsv", "clip_durations.tsv"):
        dst = os.path.join(META, name)
        if os.path.exists(dst):
            continue
        print(f"downloading {name} ...")
        with httpx.stream("GET", f"{src}/{name}", timeout=None) as r:
            r.raise_for_status()
            with open(dst + ".part", "wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    f.write(chunk)
        os.replace(dst + ".part", dst)


DB = os.path.join(OUT, "voices.db")


def build_db(rebuild: bool = False):
    """One-time: load the TSVs into SQLite (only labelled, single-accent-group clips), then drop the TSV cache."""
    import sqlite3, shutil
    if os.path.exists(DB) and not rebuild:
        return
    ensure_meta(voice_source())
    tmp = DB + ".part"
    if os.path.exists(tmp):
        os.remove(tmp)
    dur = pd.read_csv(os.path.join(META, "clip_durations.tsv"), sep="	", dtype={"clip": str}).set_index("clip")["duration[ms]"]
    con = sqlite3.connect(tmp)
    total = kept = 0
    for ch in pd.read_csv(os.path.join(META, "validated.tsv"), sep="	", quoting=3, dtype=str, chunksize=200_000,
                          usecols=["client_id", "path", "sentence", "up_votes", "down_votes", "age", "gender", "accents"]):
        total += len(ch)
        ch = ch[ch.gender.isin(["male_masculine", "female_feminine"]) & ch.age.notna() & ch.accents.notna()]
        hits = pd.DataFrame({g: ch.accents.str.contains(rx, case=False) for g, rx in ACCENT_GROUPS.items()})
        ch = ch[hits.sum(axis=1) == 1].copy()
        if ch.empty:
            continue
        ch["accent_group"] = hits.loc[ch.index].idxmax(axis=1)
        ch["dur_ms"] = ch.path.map(dur)
        ch["up"], ch["down"] = ch.up_votes.astype(int), ch.down_votes.astype(int)
        ch["words"] = ch.sentence.fillna("").str.split().str.len()
        ch[["client_id", "path", "sentence", "up", "down", "age", "gender", "accent_group", "dur_ms", "words"]].to_sql(
            "clips", con, if_exists="append", index=False)
        kept += len(ch)
    con.execute("CREATE INDEX ix_bucket ON clips(accent_group, gender, age)")
    con.execute("CREATE INDEX ix_client ON clips(client_id)")
    con.execute("CREATE TABLE speakers AS SELECT client_id, MIN(accent_group) accent_group, MIN(gender) gender, MIN(age) age, "
                "COUNT(*) n_clips FROM clips GROUP BY client_id "
                "HAVING COUNT(DISTINCT age)=1 AND COUNT(DISTINCT gender)=1 AND COUNT(DISTINCT accent_group)=1")
    con.execute("CREATE INDEX ix_spk ON speakers(accent_group, gender, age)")
    con.commit(); con.close()
    os.replace(tmp, DB)
    shutil.rmtree(META, ignore_errors=True)   # TSVs are re-downloadable; the DB is all we need
    print(f"{DB}: kept {kept:,} of {total:,} clips")


if __name__ == "__main__":
    build_db(rebuild=True)

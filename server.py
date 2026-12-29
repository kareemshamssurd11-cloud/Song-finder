import os
import subprocess
import tempfile
import requests
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel
from shazamio import Shazam

app = FastAPI(title="Song Finder Backend (Shazam + AudD)")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)

shazam = Shazam()


class VideoReq(BaseModel):
    url: str
    auddApiKey: str | None = None


def get_duration(path: str) -> float:
    try:
        out = subprocess.check_output(
            [
                "ffprobe",
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-of",
                "default=noprint_wrappers=1:nokey=1",
                path,
            ],
            text=True,
            timeout=15,
        ).strip()
        return float(out)
    except Exception:
        return 0.0


@app.get("/")
def health_check():
    return {"status": "ok", "engine": "shazam+audd", "endpoint": "POST /identify"}


@app.post("/identify")
async def identify(req: VideoReq):
    video_url = req.url.strip()
    if not video_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="رابط الفيديو غير صالح.")

    token = (req.auddApiKey or os.getenv("AUDD_API_KEY", "")).strip()

    with tempfile.TemporaryDirectory() as tmp:
        full_path = os.path.join(tmp, "full.mp3")
        try:
            subprocess.run(
                [
                    "yt-dlp",
                    "-x",
                    "--audio-format",
                    "mp3",
                    "--no-playlist",
                    "-o",
                    full_path,
                    video_url,
                ],
                check=True,
                capture_output=True,
                text=True,
                timeout=60,
            )
        except subprocess.CalledProcessError as exc:
            raise HTTPException(
                status_code=422,
                detail=f"تعذر استخراج الصوت من الرابط: {exc.stderr[:200]}",
            ) from exc

        dur = get_duration(full_path)
        starts = [0] if dur < 12 else [2, max(0, int(dur * 0.35)), max(0, int(dur * 0.65))]

        # 1) التعرف من الصوت نفسه عبر Shazam على 3 مقاطع مختلفة
        for idx, start in enumerate(starts):
            clip = os.path.join(tmp, f"clip_{idx}.mp3")
            subprocess.run(
                [
                    "ffmpeg",
                    "-y",
                    "-ss",
                    str(start),
                    "-t",
                    "12",
                    "-i",
                    full_path,
                    "-ac",
                    "1",
                    "-ar",
                    "44100",
                    clip,
                ],
                capture_output=True,
            )
            if not os.path.exists(clip) or os.path.getsize(clip) < 5000:
                continue
            try:
                out = await shazam.recognize(clip)
                track = out.get("track") or {}
                if track.get("title"):
                    return {
                        "title": track["title"],
                        "artist": track.get("subtitle", ""),
                        "platform": f"Shazam Audio Match (جزء {idx + 1})",
                        "meta": "تم التعرّف مباشرة من بصمة الصوت داخل الفيديو",
                    }
            except Exception:
                pass

        # 2) احتياطي: AudD على مقطع نظيف من نص الفيديو
        if token:
            mid = max(0, int(dur * 0.3)) if dur > 15 else 0
            clip_audd = os.path.join(tmp, "audd.mp3")
            subprocess.run(
                ["ffmpeg", "-y", "-ss", str(mid), "-t", "15", "-i", full_path, clip_audd],
                capture_output=True,
            )
            target = (
                clip_audd
                if os.path.exists(clip_audd) and os.path.getsize(clip_audd) > 5000
                else full_path
            )
            try:
                with open(target, "rb") as audio_file:
                    resp = requests.post(
                        "https://api.audd.io/",
                        data={"api_token": token, "return": "spotify"},
                        files={"file": audio_file},
                        timeout=30,
                    )
                    resp.raise_for_status()
                    res = (resp.json() or {}).get("result") or {}
                if res.get("title"):
                    spotify_url = ((res.get("spotify") or {}).get("external_urls") or {}).get("spotify")
                    return {
                        "title": res["title"],
                        "artist": res.get("artist", ""),
                        "platform": "AudD Audio Match",
                        "meta": f"الألبوم: {res.get('album', 'غير معروف')}",
                        "spotifyUrl": spotify_url,
                    }
            except requests.RequestException:
                pass

    return {
        "title": "لم يتم التعرف على الأغنية",
        "artist": "",
        "platform": "تم فحص 3 مقاطع من الصوت",
        "meta": "جرّب رابط فيديو بصوت أوضح أو أطول شوية.",
    }

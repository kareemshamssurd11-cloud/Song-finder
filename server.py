import os
import subprocess
import tempfile
import requests
from fastapi import FastAPI, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from pydantic import BaseModel

app = FastAPI(title="Spotify Song Finder Backend")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)


class VideoReq(BaseModel):
    url: str
    auddApiKey: str | None = None


@app.get("/")
def health_check():
    return {"status": "ok", "endpoint": "POST /identify"}


@app.post("/identify")
def identify(req: VideoReq):
    video_url = req.url.strip()
    if not video_url.startswith(("http://", "https://")):
        raise HTTPException(status_code=400, detail="رابط الفيديو غير صالح.")

    api_token = (req.auddApiKey or os.getenv("AUDD_API_KEY", "")).strip()
    if not api_token:
        raise HTTPException(
            status_code=400,
            detail="مفتاح AUDD_API_KEY غير موجود. أضفه كمتغير بيئة أو في إعدادات الموقع.",
        )

    with tempfile.TemporaryDirectory() as tmp:
        out_path = os.path.join(tmp, "audio.mp3")
        try:
            subprocess.run(
                [
                    "yt-dlp",
                    "-x",
                    "--audio-format",
                    "mp3",
                    "--no-playlist",
                    "-o",
                    out_path,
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
        except FileNotFoundError as exc:
            raise HTTPException(
                status_code=500,
                detail="تأكد من تثبيت yt-dlp و ffmpeg على السيرفر.",
            ) from exc

        try:
            with open(out_path, "rb") as audio_file:
                resp = requests.post(
                    "https://api.audd.io/",
                    data={"api_token": api_token, "return": "spotify"},
                    files={"file": audio_file},
                    timeout=30,
                )
                resp.raise_for_status()
                payload = resp.json()
        except requests.RequestException as exc:
            raise HTTPException(
                status_code=502,
                detail=f"تعذر الاتصال بخدمة AudD: {exc}",
            ) from exc

    result = payload.get("result") or {}
    if not result:
        return {
            "title": "لم يتم التعرف على الأغنية",
            "artist": "",
            "platform": "تم التحليل عبر السيرفر",
            "meta": "جرّب مقطع فيديو أوضح أو أطول شوية.",
        }

    spotify_info = result.get("spotify") or {}
    spotify_url = (spotify_info.get("external_urls") or {}).get("spotify")
    return {
        "title": result.get("title", "أغنية غير معروفة"),
        "artist": result.get("artist", ""),
        "platform": "تم التحليل عبر السيرفر",
        "meta": f"الألبوم: {result.get('album', 'غير معروف')}",
        "spotifyUrl": spotify_url,
    }

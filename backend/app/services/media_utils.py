"""Media inspection & lossless WebM remux utilities (writes Duration & Cues seek index)."""
from __future__ import annotations

import json
import logging
import shutil
import subprocess
import uuid
from fastapi import HTTPException, status
from functools import lru_cache
from pathlib import Path
from typing import Any, Dict, Optional

log = logging.getLogger("interview_new.media_utils")


@lru_cache(maxsize=2)
def _find_binary(name: str) -> Optional[str]:
    found = shutil.which(name)
    if found:
        return found
    # Check WinGet package cache on Windows when service started without updated PATH
    winget_dir = Path.home() / "AppData" / "Local" / "Microsoft" / "WinGet" / "Packages"
    if winget_dir.exists():
        exe = f"{name}.exe"
        for cand in winget_dir.glob(f"**/{exe}"):
            if cand.is_file():
                return str(cand)
    return None


def probe_media_info(file_path: Path) -> Dict[str, Any]:
    """Probe a media file with ffprobe for validity, stream presence, and container duration."""
    if not file_path.exists() or not file_path.is_file() or file_path.stat().st_size == 0:
        return {"valid": False, "duration_sec": None, "has_video": False, "has_audio": False}

    ffprobe = _find_binary("ffprobe")
    if not ffprobe:
        return {"valid": True, "duration_sec": None, "has_video": True, "has_audio": False}

    try:
        proc = subprocess.run(
            [
                ffprobe,
                "-v",
                "error",
                "-show_entries",
                "format=duration",
                "-show_entries",
                "stream=index,codec_type",
                "-of",
                "json",
                str(file_path),
            ],
            capture_output=True,
            text=True,
            timeout=12,
        )
        if proc.returncode != 0:
            return {"valid": False, "duration_sec": None, "has_video": False, "has_audio": False}

        data = json.loads(proc.stdout or "{}")
        fmt = data.get("format") or {}
        streams = data.get("streams") or []
        has_video = any(s.get("codec_type") == "video" for s in streams)
        has_audio = any(s.get("codec_type") == "audio" for s in streams)
        raw_dur = fmt.get("duration")
        dur_sec: Optional[float] = None
        if raw_dur not in (None, "", "N/A"):
            try:
                val = float(raw_dur)
                if val > 0:
                    dur_sec = val
            except (TypeError, ValueError):
                pass
        return {
            "valid": bool(streams),
            "duration_sec": dur_sec,
            "has_video": has_video,
            "has_audio": has_audio,
        }
    except Exception as exc:
        log.debug("ffprobe failed for %s: %s", file_path, exc)
        return {"valid": False, "duration_sec": None, "has_video": False, "has_audio": False}


def remux_webm_seekable(file_path: Path, audio_source_path: Optional[Path] = None) -> Dict[str, Any]:
    """
    Losslessly remux a MediaRecorder .webm file so it contains Segment Duration
    and front-loaded Cues (seek index), optionally muxing an audio track from
    audio_source_path when the video file lacks audio.
    """
    if not file_path.exists() or file_path.stat().st_size == 0:
        return {"remuxed": False, "valid": False, "duration_sec": None, "has_audio": False}

    info = probe_media_info(file_path)
    if not info["valid"]:
        return {"remuxed": False, **info}

    ffmpeg = _find_binary("ffmpeg")
    if not ffmpeg:
        return {"remuxed": False, **info}

    use_audio_src = False
    if audio_source_path and not info["has_audio"]:
        aud_info = probe_media_info(audio_source_path)
        if aud_info["valid"] and aud_info["has_audio"]:
            use_audio_src = True

    tmp_path = file_path.with_name(f".remux_{uuid.uuid4().hex[:8]}{file_path.suffix or '.webm'}")
    cmd = [ffmpeg, "-y", "-v", "error", "-fflags", "+genpts", "-i", str(file_path)]
    if use_audio_src and audio_source_path is not None:
        cmd.extend([
            "-fflags", "+genpts", "-i", str(audio_source_path),
            "-map", "0:v:0", "-map", "1:a:0",
            "-c", "copy", "-cues_to_front", "1", "-shortest",
            str(tmp_path),
        ])
    else:
        cmd.extend([
            "-c", "copy", "-map", "0", "-cues_to_front", "1",
            str(tmp_path),
        ])

    try:
        proc = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
        if proc.returncode == 0 and tmp_path.exists() and tmp_path.stat().st_size > 0:
            new_info = probe_media_info(tmp_path)
            if new_info["valid"]:
                tmp_path.replace(file_path)
                return {"remuxed": True, **new_info}
        tmp_path.unlink(missing_ok=True)
    except Exception as exc:
        log.debug("ffmpeg remux failed for %s: %s", file_path, exc)
        tmp_path.unlink(missing_ok=True)

    return {"remuxed": False, **info}


def safe_uploads_subpath(uploads_dir: Path, rel_path: str) -> Optional[Path]:
    """Resolve a /uploads/... or recordings/... path safely inside uploads_dir."""
    cleaned = (rel_path or "").strip()
    if cleaned.startswith("/uploads/"):
        cleaned = cleaned[len("/uploads/"):]
    cleaned = cleaned.lstrip("/\\")
    if not cleaned:
        return None
    base = uploads_dir.resolve()
    target = (base / cleaned).resolve()
    try:
        target.relative_to(base)
    except ValueError:
        return None
    return target


def finalize_recording_file(
    uploads_dir: Path,
    rel_path: str,
    *,
    reported_duration_sec: int = 0,
    audio_source_rel: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Remux a saved recording in-place so Duration and Cues exist, mux audio from
    audio_source_rel if needed, and return updated duration_sec / size_mb / metadata.
    """
    target = safe_uploads_subpath(uploads_dir, rel_path)
    if target is None or not target.exists() or not target.is_file():
        return {
            "duration_sec": max(0, int(reported_duration_sec or 0)),
            "size_mb": 0.0,
            "has_audio": False,
            "seekable_fixed": False,
            "corrupted": False,
        }

    aud_target = safe_uploads_subpath(uploads_dir, audio_source_rel) if audio_source_rel else None
    res = remux_webm_seekable(target, audio_source_path=aud_target)
    size_mb = round(target.stat().st_size / (1024 * 1024), 2)
    probed_dur = res.get("duration_sec")
    dur_sec = (
        max(1, int(round(probed_dur)))
        if isinstance(probed_dur, (int, float)) and probed_dur > 0
        else max(0, int(reported_duration_sec or 0))
    )
    valid = bool(res.get("valid", False))
    return {
        "duration_sec": dur_sec,
        "size_mb": size_mb,
        "has_audio": bool(res.get("has_audio", False)),
        "seekable_fixed": bool(res.get("remuxed") or (probed_dur is not None)),
        "corrupted": not valid,
    }


ALLOWED_AVATAR_EXTS = {".png", ".jpg", ".jpeg", ".webp"}
MAX_AVATAR_BYTES = 2 * 1024 * 1024


def remove_upload_file(uploads_dir: Path, rel_path: Optional[str]) -> None:
    """Safely delete an uploaded file under uploads_dir from its /uploads/... reference."""
    if not rel_path:
        return
    target = safe_uploads_subpath(uploads_dir, rel_path)
    if target is not None and target.exists() and target.is_file():
        target.unlink(missing_ok=True)


def _is_valid_image_bytes(ext: str, raw_bytes: bytes) -> bool:
    if ext == ".png":
        return raw_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    if ext in {".jpg", ".jpeg"}:
        return raw_bytes.startswith(b"\xff\xd8\xff")
    if ext == ".webp":
        return len(raw_bytes) >= 12 and raw_bytes[:4] == b"RIFF" and raw_bytes[8:12] == b"WEBP"
    return False


def save_validated_avatar(uploads_dir: Path, tenant_id: str, filename: str, raw_bytes: bytes) -> str:
    """Validate and store an organization head profile photo under uploads/avatars/<tenant_id>/."""
    ext = Path(filename or "").suffix.lower()
    if ext not in ALLOWED_AVATAR_EXTS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PNG, JPG, or WEBP profile photos are allowed.",
        )
    if not raw_bytes:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded photo file is empty.")
    if len(raw_bytes) > MAX_AVATAR_BYTES:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Profile photo must be under 2 MB.")
    if not _is_valid_image_bytes(ext, raw_bytes):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Invalid or corrupted image file.")

    tid = "".join(c for c in (tenant_id or "").strip().lower() if c.isalnum() or c in ("_", "-")) or "default"
    target_dir = uploads_dir / "avatars" / tid
    target_dir.mkdir(parents=True, exist_ok=True)
    out_name = f"head_{uuid.uuid4().hex[:12]}{ext}"
    (target_dir / out_name).write_bytes(raw_bytes)
    return f"/uploads/avatars/{tid}/{out_name}"

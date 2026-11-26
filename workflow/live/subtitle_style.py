"""Apply subtitle display rules to existing previews without re-running ASR."""

import shutil
import tempfile
from pathlib import Path

import pysubs2

from workflow.runtime import locked
from workflow.subtitle_presentation import style_ass, trim_caption_punctuation


def refresh(concert):
    summary = {"checked": 0, "updated": 0, "files": 0, "events": 0, "blocked": {}}
    for item in concert.song_items():
        name = item["name"]
        directory = concert.song_dir(item)
        subs = directory / "subs"
        try:
            with locked(directory / ".workflow-job.lock"):
                paths = [subs / name for name in ("lyrics.ass", "lyrics_literal.ass", "lyrics_poetic.ass")]
                if not paths[0].is_file():
                    raise ValueError("缺少已生成的字幕预览")
                trim_trailing = trim_caption_punctuation(directory)
                changes = []
                for path in paths:
                    if not path.is_file():
                        continue
                    captions = pysubs2.load(str(path))
                    events = style_ass(captions, trim_trailing=trim_trailing)
                    if events:
                        changes.append((path, captions, events))
                if changes:
                    reports = directory / "reports"
                    reports.mkdir(exist_ok=True)
                    backup = tempfile.mkdtemp(prefix="before-subtitle-style-", dir=reports)
                    with tempfile.TemporaryDirectory(dir=subs) as staging:
                        for path, captions, _ in changes:
                            shutil.copy2(path, backup)
                            captions.save(str(Path(staging) / path.name))
                        for path, _, _ in changes:
                            (Path(staging) / path.name).replace(path)
                    summary["updated"] += 1
                    summary["files"] += len(changes)
                    summary["events"] += sum(events for _, _, events in changes)
                summary["checked"] += 1
        except (OSError, ValueError) as exc:
            summary["blocked"][name] = str(exc)
    return summary

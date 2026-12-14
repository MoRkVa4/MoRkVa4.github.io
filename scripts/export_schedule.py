#!/usr/bin/env python3
"""Export the public EduPage timetable as static JSON for GitHub Pages."""

from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from task import fetch_current_schedule


def export_schedule(output_path: Path) -> None:
	snapshot = fetch_current_schedule()
	now = datetime.now(ZoneInfo("Asia/Tashkent"))
	payload = {
		"timetable": snapshot.timetable_name,
		"groups": snapshot.groups,
		"days": snapshot.days,
		"schedules": snapshot.schedules,
	}

	if output_path.exists():
		try:
			previous = json.loads(output_path.read_text(encoding="utf-8"))
		except (OSError, json.JSONDecodeError) as error:
			raise RuntimeError(f"Could not read existing schedule JSON: {output_path}") from error
		if all(previous.get(key) == value for key, value in payload.items()):
			payload["updated_at"] = previous.get("updated_at", "")
		else:
			payload["updated_at"] = now.strftime("%d.%m.%Y %H:%M")
	else:
		payload["updated_at"] = now.strftime("%d.%m.%Y %H:%M")
	payload["checked_at"] = now.isoformat(timespec="seconds")

	output_path.parent.mkdir(parents=True, exist_ok=True)
	output_path.write_text(
		json.dumps(payload, ensure_ascii=False, indent=2) + "\n",
		encoding="utf-8",
	)
	print(f"Exported {len(snapshot.groups)} groups to {output_path}")


def main() -> int:
	parser = argparse.ArgumentParser(description=__doc__)
	parser.add_argument("--output", type=Path, default=Path("schedule.json"))
	args = parser.parse_args()
	try:
		export_schedule(args.output)
	except Exception as error:
		print(f"Schedule export failed: {error}", file=sys.stderr)
		return 1
	return 0


if __name__ == "__main__":
	raise SystemExit(main())

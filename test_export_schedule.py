import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.export_schedule import export_schedule


class ScheduleExportTests(unittest.TestCase):
	def setUp(self) -> None:
		self.snapshot = SimpleNamespace(
			timetable_name="Расписание",
			groups=[{"id": "group-1", "name": "Группа 1"}],
			days=["Понедельник"],
			schedules={"group-1": [[]]},
		)

	def test_keeps_update_time_when_schedule_is_unchanged(self) -> None:
		with tempfile.TemporaryDirectory() as directory:
			output = Path(directory) / "schedule.json"
			output.write_text(json.dumps({
				"timetable": self.snapshot.timetable_name,
				"groups": self.snapshot.groups,
				"days": self.snapshot.days,
				"schedules": self.snapshot.schedules,
				"updated_at": "01.01.2026 12:00",
			}), encoding="utf-8")

			with patch("scripts.export_schedule.fetch_current_schedule", return_value=self.snapshot):
				export_schedule(output)

			self.assertEqual(json.loads(output.read_text(encoding="utf-8"))["updated_at"], "01.01.2026 12:00")

	def test_updates_time_when_schedule_changes(self) -> None:
		with tempfile.TemporaryDirectory() as directory:
			output = Path(directory) / "schedule.json"
			output.write_text(json.dumps({
				"timetable": self.snapshot.timetable_name,
				"groups": self.snapshot.groups,
				"days": self.snapshot.days,
				"schedules": {"group-1": [[{"subject": "Старое занятие"}]]},
				"updated_at": "01.01.2026 12:00",
			}), encoding="utf-8")

			with patch("scripts.export_schedule.fetch_current_schedule", return_value=self.snapshot):
				export_schedule(output)

			self.assertNotEqual(json.loads(output.read_text(encoding="utf-8"))["updated_at"], "01.01.2026 12:00")


if __name__ == "__main__":
	unittest.main()

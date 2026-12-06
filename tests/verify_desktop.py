"""Exercise the desktop against a temporary database. Optionally save real window captures."""
import argparse
from contextlib import closing
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


def verify(database, evidence):
    from PyQt6.QtCore import QTimer
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QDialogButtonBox, QLabel, QMessageBox, QTableWidget

    from desktop import FlightDesk, FlightForm, SeatMap, StatusForm

    app = QApplication([])
    app.setStyle("Fusion")
    desk = FlightDesk()
    desk.show()
    errors = []

    def capture(widget, name):
        if evidence:
            evidence.mkdir(parents=True, exist_ok=True)
            assert widget.grab().save(str(evidence / (name + ".png")))

    def wait(condition):
        deadline = time.monotonic() + 25
        while not condition():
            if errors:
                raise errors[0]
            if time.monotonic() > deadline:
                raise TimeoutError("The desktop did not reach the expected state.")
            QTest.qWait(25)
        if errors:
            raise errors[0]

    def on_dialog(kind, action):
        def poll():
            dialog = app.activeModalWidget()
            if dialog is None:
                QTimer.singleShot(20, poll)
                return
            try:
                assert isinstance(dialog, kind), (type(dialog), dialog.windowTitle())
                action(dialog)
            except Exception as exc:
                errors.append(exc)
                dialog.reject()
        QTimer.singleShot(20, poll)

    def ready():
        return desk.centralWidget().isEnabled()

    def add(dialog):
        dialog.airline.setText("SkyBot Demo")
        dialog.number.setText("SB 703")
        dialog.seats.setValue(7)
        dialog.destination.setCurrentText(dialog.origin.currentText())
        save = dialog.buttons.button(QDialogButtonBox.StandardButton.Save)
        save.click()
        assert dialog.isVisible() and dialog.error.text() == "Choose two different cities."
        capture(dialog, "02-route-validation")
        print("PASS  Same-city route stayed in the form with an explanatory error.")
        dialog.destination.setCurrentText("Cebu")
        save.click()

    def check_map(dialog):
        table = dialog.findChild(QTableWidget)
        assert table.rowCount() == 2 and table.item(1, 0).text() == "2A  Open"
        assert table.item(1, 1) is None
        assert "7 available   ·   0 booked" in [label.text() for label in dialog.findChildren(QLabel)]
        capture(dialog, "04-seat-map")
        dialog.accept()

    def delay(dialog):
        dialog.status.setCurrentIndex(dialog.status.findData("delayed"))
        dialog.minutes.setValue(25)
        dialog.accept()

    try:
        wait(lambda: ready() and desk.table.rowCount() > 0)
        count = desk.table.rowCount()
        capture(desk, "01-schedule")
        print(f"PASS  Opened {count} seeded fare entries.")
        on_dialog(FlightForm, add)
        desk.add_button.click()
        wait(lambda: ready() and desk.table.rowCount() == count + 1)
        desk.search.setText("sb 703")
        assert desk.table.rowCount() == 1
        desk.table.selectRow(0)
        fid = desk.selected()["id"]
        capture(desk, "03-created")
        print("PASS  Created the flight and found exactly one case-insensitive match.")
        on_dialog(SeatMap, check_map)
        desk.seat_button.click()
        wait(lambda: ready() and desk._callback is None)
        print("PASS  Seven seats rendered from 1A to 2A, with no 2B.")
        on_dialog(StatusForm, delay)
        desk.edit_button.click()
        wait(lambda: ready() and "25 min" in desk.table.item(0, 6).text())
        desk.status_filter.setCurrentIndex(desk.status_filter.findData("on_time"))
        assert desk.table.rowCount() == 0
        desk.status_filter.setCurrentIndex(desk.status_filter.findData("delayed"))
        assert desk.table.rowCount() == 1
        with closing(sqlite3.connect(database)) as db:
            assert db.execute("SELECT status, delay_minutes FROM flights WHERE id=?", (fid,)).fetchone() == ("delayed", 25)
        desk.table.selectRow(0)
        capture(desk, "05-updated")
        print("PASS  Status and 25-minute delay persisted and both status filters agreed.")
        on_dialog(QMessageBox, lambda msg: msg.button(QMessageBox.StandardButton.No).click())
        desk.delete_button.click()
        assert desk.table.rowCount() == 1
        print("PASS  Declining deletion preserved the selected entry.")
        on_dialog(QMessageBox, lambda msg: msg.button(QMessageBox.StandardButton.Yes).click())
        desk.delete_button.click()
        wait(lambda: ready() and desk.table.rowCount() == 0)
        with closing(sqlite3.connect(database)) as db:
            for table in ("flights", "seats"):
                key = "id" if table == "flights" else "flight_id"
                assert db.execute(f"SELECT count(*) FROM {table} WHERE {key}=?", (fid,)).fetchone()[0] == 0
        capture(desk, "06-deleted")
        print("PASS  Confirmed deletion removed one flight and all seven related seats.")
    finally:
        desk.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory() as directory:
        database = Path(directory) / "verification.db"
        os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///" + database.as_posix()
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        verify(database, args.evidence)

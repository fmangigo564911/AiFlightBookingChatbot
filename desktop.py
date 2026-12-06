"""SkyBot's local flight schedule desk. Launch with python desktop.py."""
import asyncio
import sys

from PyQt6.QtCore import QDateTime, QObject, QThread, Qt, pyqtSignal, pyqtSlot
from PyQt6.QtGui import QColor
from PyQt6.QtWidgets import (
    QAbstractItemView, QApplication, QComboBox, QDateTimeEdit, QDialog,
    QDialogButtonBox, QDoubleSpinBox, QFormLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMainWindow, QMessageBox, QPushButton, QSpinBox,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from config import VALID_CITIES
from models import engine
from schedule_service import FlightCreate, FlightUpdate, create_flight, delete_flight, list_flights, update_flight
from seed_data import seed_database
from transactions import get_flight_seats


STATUS = {"on_time": "On time", "delayed": "Delayed", "cancelled": "Cancelled"}


class DatabaseWorker(QObject):
    finished = pyqtSignal(object, str)

    def __init__(self):
        super().__init__()
        self._runner = asyncio.Runner()

    @pyqtSlot(object)
    def execute(self, operation):
        try:
            result = self._runner.run(operation())
        except Exception as exc:
            self.finished.emit(None, str(exc) or type(exc).__name__)
        else:
            self.finished.emit(result, "")

    @pyqtSlot()
    def stop(self):
        try:
            self._runner.run(engine.dispose())
        finally:
            self._runner.close()
            QThread.currentThread().quit()


class FlightForm(QDialog):
    def __init__(self, parent):
        super().__init__(parent)
        self.setWindowTitle("Add a flight")
        self.setMinimumWidth(420)
        form = QFormLayout(self)
        self.airline = QLineEdit()
        self.number = QLineEdit()
        self.airline.setMaxLength(64)
        self.number.setMaxLength(32)
        self.origin = QComboBox()
        self.destination = QComboBox()
        for box in (self.origin, self.destination):
            box.addItems(sorted(VALID_CITIES))
        self.origin.setCurrentText("Manila")
        self.destination.setCurrentText("Cebu")
        self.depart = QDateTimeEdit(QDateTime.currentDateTime().addDays(1))
        self.arrive = QDateTimeEdit(self.depart.dateTime().addSecs(5400))
        for field in (self.depart, self.arrive):
            field.setCalendarPopup(True)
            field.setDisplayFormat("dd MMM yyyy  HH:mm")
        self.price = QDoubleSpinBox()
        self.price.setRange(0.01, 9999999.99)
        self.price.setValue(1500)
        self.seats = QSpinBox()
        self.seats.setRange(1, 180)
        self.seats.setValue(90)
        for label, field in (("Airline", self.airline), ("Flight number", self.number),
                             ("From", self.origin), ("To", self.destination),
                             ("Departure", self.depart), ("Arrival", self.arrive),
                             ("Saver fare (PHP)", self.price), ("Seats", self.seats)):
            form.addRow(label, field)
        self.error = QLabel()
        self.error.setWordWrap(True)
        self.error.setStyleSheet("color: #a43a26")
        form.addRow(self.error)
        self.buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        self.buttons.accepted.connect(self.accept)
        self.buttons.rejected.connect(self.reject)
        form.addRow(self.buttons)

    def accept(self):
        depart = self.depart.dateTime().toPyDateTime().replace(second=0, microsecond=0)
        arrive = self.arrive.dateTime().toPyDateTime().replace(second=0, microsecond=0)
        minutes = int((arrive - depart).total_seconds() // 60)
        if not self.airline.text().strip() or not self.number.text().strip():
            self.error.setText("Enter the airline and flight number.")
            return
        if self.origin.currentText() == self.destination.currentText():
            self.error.setText("Choose two different cities.")
            return
        if not 1 <= minutes <= 1440:
            self.error.setText("Arrival must be between 1 minute and 24 hours after departure.")
            return
        self.payload = FlightCreate(
            airline=self.airline.text().strip(), flight_number=self.number.text().strip().upper(),
            departure_city=self.origin.currentText(), destination_city=self.destination.currentText(),
            departure_time=depart, arrival_time=arrive, duration_minutes=minutes,
            price=self.price.value(), total_seats=self.seats.value(),
        )
        super().accept()


class StatusForm(QDialog):
    def __init__(self, flight, parent):
        super().__init__(parent)
        self.setWindowTitle("Update flight status")
        form = QFormLayout(self)
        form.addRow(QLabel(f"{flight['flight_number']}  ·  {flight['departure_time']}"))
        self.status = QComboBox()
        for key, label in STATUS.items():
            self.status.addItem(label, key)
        self.status.setCurrentIndex(self.status.findData(flight["status"]))
        self.minutes = QSpinBox()
        self.minutes.setRange(1, 1440)
        self.minutes.setValue(max(1, flight["delay_minutes"]))
        self.minutes.setEnabled(self.status.currentData() == "delayed")
        self.status.currentIndexChanged.connect(lambda: self.minutes.setEnabled(self.status.currentData() == "delayed"))
        form.addRow("Status", self.status)
        form.addRow("Delay (minutes)", self.minutes)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        form.addRow(buttons)

    def update_values(self):
        status = self.status.currentData()
        return FlightUpdate(status=status, delay_minutes=self.minutes.value() if status == "delayed" else 0)


def read_only_table(headers):
    table = QTableWidget(0, len(headers))
    table.setHorizontalHeaderLabels(headers)
    table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    table.setAlternatingRowColors(True)
    table.verticalHeader().hide()
    table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    return table


class SeatMap(QDialog):
    def __init__(self, flight, seats, parent):
        super().__init__(parent)
        self.setWindowTitle(f"Seat map · {flight['flight_number']}")
        self.resize(720, 510)
        layout = QVBoxLayout(self)
        layout.addWidget(QLabel(f"{flight['departure_city']}  →  {flight['destination_city']}   ·   {flight['departure_time']}"))
        booked = sum(seat["is_booked"] for seat in seats)
        layout.addWidget(QLabel(f"{len(seats) - booked} available   ·   {booked} booked"))
        table = read_only_table(list("ABCDEF"))
        table.setSelectionMode(QAbstractItemView.SelectionMode.NoSelection)
        for seat in seats:
            number = seat["seat_number"]
            row = int(number[:-1]) - 1
            column = "ABCDEF".index(number[-1])
            if row >= table.rowCount():
                table.setRowCount(row + 1)
            occupied = seat["is_booked"]
            label = "Booked" if occupied else "Open"
            cell = QTableWidgetItem(f"{number}  {label}")
            cell.setTextAlignment(Qt.AlignmentFlag.AlignCenter)
            cell.setBackground(QColor("#eee1d8" if occupied else "#d9f0e6"))
            cell.setForeground(QColor("#392f29" if occupied else "#114b3d"))
            table.setItem(row, column, cell)
        layout.addWidget(table)
        close = QDialogButtonBox(QDialogButtonBox.StandardButton.Close)
        close.rejected.connect(self.reject)
        layout.addWidget(close)


class FlightDesk(QMainWindow):
    requested = pyqtSignal(object)
    stopping = pyqtSignal()

    def __init__(self):
        super().__init__()
        self.setWindowTitle("SkyBot · Flight operations")
        self.resize(1100, 620)
        self._flights = []
        self._visible = []
        self._callback = None
        self.thread = QThread(self)
        self.worker = DatabaseWorker()
        self.worker.moveToThread(self.thread)
        self.requested.connect(self.worker.execute)
        self.stopping.connect(self.worker.stop)
        self.worker.finished.connect(self._finish)
        self.thread.finished.connect(self.worker.deleteLater)
        self.thread.start()

        panel = QWidget()
        self.setCentralWidget(panel)
        layout = QVBoxLayout(panel)
        layout.setContentsMargins(24, 18, 24, 12)
        layout.setSpacing(12)
        title = QLabel("Flight schedule")
        title.setStyleSheet("font-size:26px; font-weight:600; color:#174f46")
        layout.addWidget(title)
        bar = QHBoxLayout()
        self.search = QLineEdit()
        self.search.setPlaceholderText("Search flight number, airline, city or airport code")
        self.search.setClearButtonEnabled(True)
        self.search.textChanged.connect(self.filter_rows)
        bar.addWidget(self.search, 1)
        self.status_filter = QComboBox()
        self.status_filter.addItem("All statuses", "")
        for key, label in STATUS.items():
            self.status_filter.addItem(label, key)
        self.status_filter.currentIndexChanged.connect(self.filter_rows)
        bar.addWidget(self.status_filter)
        self.refresh = QPushButton("Refresh")
        self.refresh.clicked.connect(lambda: self.reload())
        bar.addWidget(self.refresh)
        layout.addLayout(bar)
        self.table = read_only_table(["Flight", "Airline", "From", "To", "Departure", "Fare tier", "Status"])
        self.table.horizontalHeader().setSectionResizeMode(4, QHeaderView.ResizeMode.ResizeToContents)
        self.table.itemSelectionChanged.connect(self.selection_changed)
        self.table.doubleClicked.connect(self.show_seats)
        layout.addWidget(self.table, 1)
        actions = QHBoxLayout()
        self.count = QLabel()
        actions.addWidget(self.count, 1)
        self.seat_button = QPushButton("Seat map")
        self.edit_button = QPushButton("Update status")
        self.delete_button = QPushButton("Delete flight")
        self.add_button = QPushButton("Add flight")
        self.add_button.setStyleSheet("background:#176558; color:white; padding:6px 15px")
        for button, slot in ((self.seat_button, self.show_seats), (self.edit_button, self.edit_status),
                             (self.delete_button, self.remove_flight), (self.add_button, self.add_flight)):
            button.clicked.connect(slot)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.selection_changed()
        self.run(self._initial_schedule, self.show_flights)

    async def _initial_schedule(self):
        await seed_database()
        return await list_flights()

    def run(self, operation, callback):
        self._callback = callback
        self.centralWidget().setEnabled(False)
        self.statusBar().showMessage("Loading…")
        self.requested.emit(operation)

    def _finish(self, result, error):
        self.centralWidget().setEnabled(True)
        callback, self._callback = self._callback, None
        if error:
            self.statusBar().showMessage(error)
            QMessageBox.warning(self, "Flight operations", error)
        else:
            self.statusBar().clearMessage()
            callback(result)

    def reload(self, message=""):
        def loaded(rows):
            self.show_flights(rows)
            self.statusBar().showMessage(message)
        self.run(list_flights, loaded)

    def show_flights(self, rows):
        self._flights = rows
        self.filter_rows()

    def filter_rows(self):
        query = self.search.text().strip().casefold()
        status = self.status_filter.currentData()
        self.table.clearSelection()
        self.table.setCurrentCell(-1, -1)
        self._visible = []
        for flight in self._flights:
            values = [flight[key] for key in ("flight_number", "airline", "departure_city", "destination_city", "departure_code", "destination_code")]
            if (not status or flight["status"] == status) and any(query in str(v).casefold() for v in values):
                self._visible.append(flight)
        self.table.setRowCount(len(self._visible))
        for row, flight in enumerate(self._visible):
            state = STATUS.get(flight["status"], flight["status"])
            if flight["status"] == "delayed":
                state += f" · {flight['delay_minutes']} min"
            values = [flight["flight_number"], flight["airline"], flight["departure_city"], flight["destination_city"],
                      flight["departure_time"], flight["fare_type"].title(), state]
            for column, value in enumerate(values):
                self.table.setItem(row, column, QTableWidgetItem(str(value)))
        self.count.setText(f"{len(self._visible)} of {len(self._flights)} schedule entries")
        self.selection_changed()

    def selected(self):
        row = self.table.currentRow()
        if self.table.selectedItems() and 0 <= row < len(self._visible):
            return self._visible[row]
        return None

    def selection_changed(self):
        for button in (self.seat_button, self.edit_button, self.delete_button):
            button.setEnabled(self.selected() is not None)

    def add_flight(self):
        dialog = FlightForm(self)
        if dialog.exec():
            self.run(lambda: create_flight(dialog.payload), lambda f: self.reload(f"Added {f['flight_number']}."))

    def edit_status(self):
        flight = self.selected()
        if flight:
            dialog = StatusForm(flight, self)
            if dialog.exec():
                update = dialog.update_values()
                self.run(lambda: update_flight(flight["id"], update), lambda f: self.reload(f"Updated {f['flight_number']}."))

    def remove_flight(self):
        flight = self.selected()
        if flight:
            answer = QMessageBox.question(self, "Delete flight",
                f"Delete {flight['flight_number']} ({flight['fare_type']}) on {flight['departure_time']} and its seats?",
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No, QMessageBox.StandardButton.No)
            if answer == QMessageBox.StandardButton.Yes:
                self.run(lambda: delete_flight(flight["id"]), lambda _: self.reload(f"Deleted {flight['flight_number']}."))

    def show_seats(self):
        flight = self.selected()
        if flight:
            self.run(lambda: get_flight_seats(flight["id"]), lambda seats: SeatMap(flight, seats, self).exec())

    def closeEvent(self, event):
        self.stopping.emit()
        self.thread.wait()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setStyle("Fusion")
    window = FlightDesk()
    window.show()
    sys.exit(app.exec())

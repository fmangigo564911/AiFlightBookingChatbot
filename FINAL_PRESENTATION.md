# SkyBot | CS 26 final presentation

**Matthew Alain Buenviaje and French Clarence Mangigo**  
**System introduction · Objectives · Live test cases · 20 minutes**

## 0:00–2:00 | Introduce the system

**French opens this Markdown file. Matthew has the staff desktop and passenger browser ready.**

> “Good morning. Imagine a passenger looking for a Manila-to-Cebu flight just after the staff have recorded a delay. Where should the passenger get the correct information? We built SkyBot so the staff schedule and the passenger chatbot read the same database. Today we’ll create a flight, change its status, and check what the passenger actually sees. Then we’ll make a separate demo booking.”

Point to the two open windows. **Flight Desk** is the PyQt staff application. **SkyBot in the browser** is the passenger application, served by FastAPI. Both use SQLite. Gemini helps interpret free-form questions. The timetable and seat records determine what can be booked.

## 2:00–4:00 | State the objectives

| Objective | How we will show it |
|---|---|
| Let staff create, find, update and remove an unused flight. | Follow the same flight number through all four CRUD operations. |
| Keep the schedule and the seat inventory consistent. | Save a seven-seat flight, count its seats, record a delay and retrieve that delay from the passenger browser. |
| Let a passenger complete a traceable demo reservation. | Choose an open seat, confirm a simulated payment, and retrieve the same booking reference in My Bookings. |

**Handoff to Matthew:** “For each test, I’ll say what we expect before I click. Then we’ll compare the result on screen with that expectation.”

## 4:00–11:00 | Demonstrate the staff test cases

**Demo inputs:** airline **SkyBot Demo**, flight **SB 703**, **Manila → Cebu**, **tomorrow**, **₱1,800**, **7 seats**. Leave the default future departure and later arrival. If SB 703 already exists from practice, choose an unused number and use it throughout.

| Test | What to do | What to point to and say |
|---|---|---|
| D1 · Startup | Open **Start Flight Desk.cmd**. Set **All statuses** and clear the search. | “The timetable loads. Our clean-database test seeded 312 fare entries. Today’s saved database can contain more because it retains history.” |
| D2 · Invalid input | Click **Add flight**. Fill in the demo values, but initially set both airports to **Manila**. Click **Save**. | “We expect the form to stay open. It says ‘Choose two different cities.’ That lets me correct the route before saving.” |
| D3 · Create and Read | Change **To** to **Cebu** and save. Type lowercase **sb 703** in the search field. | “This is the record we just created. The lowercase search finds the uppercase flight number.” |
| D4 · Seat boundary | Select the row and click **Seat map**. Count the first row and point to the second. Close the map. | “Seven is intentional. Six seats fill row one, and the last seat is 2A. If 2B appeared, our program would have created too many seats.” |
| D5 · Update and persistence | Select the row, click **Update status**, choose **Delayed**, enter **25** minutes and **Save**. Click **Refresh**. Try the **On time** filter, then **Delayed**. | “It disappears under On time and appears under Delayed with 25 minutes. Refresh reads back the saved change.” |

**Keep SB 703 unbooked.** Leave the staff search on that number. French now switches to the passenger browser.

## 11:00–16:00 | Demonstrate the passenger test cases

**Test P1 · The passenger sees the staff update.** In the signed-in browser, click **New chat** and type `Search flights from Manila to Cebu tomorrow`. Find the card for **SB 703** and point to the **25-minute delay**. Read the number aloud so the panel can compare it with the desktop row.

> “This search started from another interface, but it returned the update Matthew just saved. That is our evidence that the staff and passenger views share schedule data.”

**Test P2 · A booking can be retrieved.** Start **New chat** and type `Can you suggest a route for Davao to Siargao?`. Click a date with available seats, choose a fare on a different flight, then click an open seat. Click **GCash → Confirm demo payment → My Bookings**. If the route has no available seats that day, use a route and date offered by the timetable.

> “Before I confirm, I expect a receipt and a booking reference for this seat. Here they are. Now I’ll open My Bookings and match that reference and seat with the receipt. This is a simulated payment.”

## 16:00–18:00 | Demonstrate safe deletion

Return to **Flight Desk**, find **SB 703** and verify its flight number and date in the confirmation dialog.

| Test | What to do | Expected result |
|---|---|---|
| D6 · Decline deletion | Click **Delete flight → No**. | The row is still present. Selecting Delete alone does not remove it. |
| D7 · Confirm deletion | Select the same unused row, click **Delete flight → Yes**, and keep the search visible. | Zero matching rows. The desktop test also checks that zero seat rows remain for that flight ID. |

> “This is our Delete operation. A passenger cancellation works differently. It updates the reservation to cancelled, releases the seat, and preserves its history. A staff member cannot delete a flight that already has booking history.”

## 18:00–20:00 | Show evidence, conclude and take questions

Return to this Markdown file. On the final-presentation rehearsal, **17 backend tests passed** and the **desktop verifier passed D1–D7** on temporary databases. The older exam reports record the results from their own earlier runs. If asked for evidence, show the rehearsal output or rerun the commands below.

> “We demonstrated all three objectives. Staff maintained a schedule entry, the passenger saw the same saved delay, and a confirmed reservation could be retrieved by its reference. SkyBot uses a simulated timetable and payment gateway. Thank you. We’re ready for your questions.”

### Short answers for the defense

- **Where is CRUD implemented?** “The buttons are in `desktop.py`. They call `create_flight`, `list_flights`, `update_flight` and `delete_flight` in `schedule_service.py`. The admin routes in `main.py` expose those operations over HTTP.”
- **What happens if two passengers choose the same seat?** “The booking transaction checks and reserves the seat. Our concurrency test sends two attempts for one seat and checks that only one succeeds.”
- **What happens if payment fails?** “The transaction rolls back. Our failure test reads the seat afterward and checks that it is still open.”
- **Where did you use object-oriented programming?** “Our FlightForm inherits from Qt’s QDialog and overrides accept. The same-city test showed exactly what that override does when someone presses Save.”
- **Why are there two interfaces?** “Staff change the timetable on a trusted local workstation. Passengers use the browser to find seats and manage their own bookings.”
- **What is a limitation?** “Each fare entry has its own seat inventory in this prototype. A production design could share one physical seat map across fare tiers.”

## Before class | Pair checklist

- Bring **one printed copy of the instructor’s official rubric per pair**. Download the rubric itself from Blackboard. This script and the instructions screenshot are separate from that rubric.
- Rehearse with both windows open and a demo passenger account signed in. In VS Code, open this Markdown file and press **Ctrl+Shift+V** to present its preview. PowerPoint is optional.
- Open **Start Flight Desk.cmd** from the project folder. For the browser, try [SkyBot](http://127.0.0.1:8001/) first. If the page is offline, run the following commands and leave PowerShell open.

```powershell
cd C:\Users\yvonn\flight-booking-chatbot
.\.venv-desk\Scripts\python.exe -m uvicorn main:app --port 8001
```

- In a **second PowerShell** window in the same folder, run the checks below before class. Keep the output available. Both use isolated test databases.

```powershell
.\.venv-desk\Scripts\python.exe -m unittest discover -s tests -v
.\.venv-desk\Scripts\python.exe tests\verify_desktop.py
```

- **If a button is disabled**, select the matching row again. **If the flight disappears**, check the search text and status filter. **If a deletion is blocked**, use a fresh unbooked row. **If free-form chat is offline**, use the route, seat and payment buttons.
- Keep the [desktop report and test-case table](CS26_Exam3_Buenviaje_Mangigo.md) and [exam screenshots](CS26_Exam3_Buenviaje_Mangigo.pdf) ready as backup. The instructor permits joining class when it is another pair’s turn and says attendance will no longer be taken once presentations start.

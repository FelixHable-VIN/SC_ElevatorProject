# WP-4 Floor access control — design note

Owner: Member 4 · Reviewer: Member 5 · Branch: `floor_access_control`
Implements F-ACC-01 … F-ACC-13, N-SEC-02, N-SEC-03 (SRS 3.2.9, 3.5.4).
Status: implemented, 60 tests green, full suite 191 tests green.

---

## [FILES]

| File | Purpose |
|---|---|
| `ec/access.py` | Card Reader handling and floor-access checks for all cabs. |
| `tests/test_access.py` | One test per acceptance criterion, plus `test_decision_qNN_*` tests for every decision. |
| `docs/open-questions.md` items 9–20 | The SRS gaps behind each decision, with the test that verifies it. |
| `docs/wp4-access-control.md` | This note. |

Existing modules used without changes: `ec/clock.py`, `ec/config.py`,
`ec/signals.py`, `ec/equipment.py`, and `ec/simulator.py` in tests only.

---

## [DEPENDENCIES]

Everything below is now in `main` (WP-1 `cab.py` and WP-6 `controller.py`,
`eventlog.py` landed on 14 Nov). The unit tests still use `StubCab` to keep
access control testable on its own; the integration tests at the end of
`tests/test_access.py` run the same criteria through the real cabs and
controller.

| Req. | Depends on | Status |
|---|---|---|
| F-ACC-01 | `Config.PUBLIC_FLOORS`; registration by `cab.py` | done, integration-tested |
| F-ACC-02 | `SimulationClock.now_datetime()`; table loaded by `controller.py` | done |
| F-ACC-03 | `Config.CARD_UNLOCK_TIME`, `SimulationClock.at()`, `play_card_tone`, cab message | done, integration-tested |
| F-ACC-04 | `SimulationClock.at()` for the 3 s message; record to the event log | done |
| F-ACC-05 | `cab.py` applies F-CAB-02 on a "no" from `is_selectable` | done, integration-tested |
| F-ACC-06 | `SimulationClock.now_datetime()` | done, integration-tested |
| F-ACC-07 | `cab.py` calls `on_doors_closing` when the doors enter Closing (question 15) | done, integration-tested |
| F-ACC-08 | nothing outside this module | done, integration-tested |
| F-ACC-09 | `controller.py` routes `on_credential_table_reload` to `reload_table` | done; reload *authorization* open (question 20e) |
| F-ACC-10 | `controller.py` switches the readers for OFF, fire recall and SERVICE; `cab.py` forwards cards only in AUTO / HOLD | done, integration-tested |
| F-ACC-11 | `eventlog.record_access_check` | done, integration-tested |
| F-ACC-12 | `controller.turn_on` loads the table; `send_staff_alert` | done, integration-tested |
| F-ACC-13 | `Config.STAFF_CREDENTIAL_LIST`, `Config.ALL_FLOORS` | done, integration-tested |
| N-SEC-02 | same check as F-ACC-05 | done, integration-tested |
| N-SEC-03 | `cab.py` leaves the queue and lamp alone on a refusal | done, integration-tested |

---|---|
| F-ACC-01 | `Config.PUBLIC_FLOORS` (done). The actual registration is WP-1's job (`cab.py`). |
| F-ACC-02 | `SimulationClock.now_datetime()` for the validity period (done). The CREDENTIAL TABLE arrives through `load_table` / `reload_table`, called by WP-6. |
| F-ACC-03 | `Config.CARD_UNLOCK_TIME`, `SimulationClock.at()`, `ElevatorEquipment.play_card_tone` and `set_cab_message` (all done). |
| F-ACC-04 | `SimulationClock.at()` for the 3 s message. The record goes to the F-ACC-11 sink. |
| F-ACC-05 | WP-1, because F-CAB-02 is the requirement that says "don't register, keep the lamp off, show the message for 3 s". Tests use `StubCab`. |
| F-ACC-06 | `SimulationClock.now_datetime()`. The simulated start date is open question 5. |
| F-ACC-07 | A "doors begin to close" notification. The controller (WP-6) calls `on_doors_closing` when `DoorController` enters Closing (question 15). |
| F-ACC-08 | Nothing outside this module. |
| F-ACC-09 | WP-6 routes `EquipmentObserver.on_credential_table_reload` to `reload_table`. Reload *authorization* waits for WP-6 (the observer carries no credential id). |
| F-ACC-10 | WP-5 (fire recall, F-FIR-06) and WP-6 (modes) call `set_card_reader_enabled`. The full acceptance test is a WP-5/WP-6 integration test. |
| F-ACC-11 | `eventlog.py` (WP-6, not built yet). Takes a `record` callback in the constructor so WP-4 isn't blocked. |
| F-ACC-12 | Turn ON (WP-6; F-SYS-01 loads the table) and `send_staff_alert` (done). |
| F-ACC-13 | `Config.STAFF_CREDENTIAL_LIST` and `Config.ALL_FLOORS` (done). |
| N-SEC-02 | WP-1. In practice this is the same check as F-ACC-05. Tests use `StubCab`. |
| N-SEC-03 | WP-1's queue and `set_floor_button_lamp`. Tests use `StubCab`. |

---

## [REQUIREMENTS TO IMPLEMENT]

| Req. | What it requires | Where | Test(s) |
|---|---|---|---|
| F-ACC-01 | Public floors need no card. Pressing B1 or 1 is accepted without a credential. | `is_selectable` | `test_f_acc_01_*` |
| F-ACC-02 | Check a card against the CREDENTIAL TABLE within 0.5 s. A card is valid only if it is listed, not revoked and within its validity period. | `present_card`, `_evaluate` | `test_f_acc_02_*` |
| F-ACC-03 | A valid card unlocks its floors for 10 s, plays a tone and shows "Select your floor". | `_grant`, `_refresh_message` | `test_f_acc_03_*` |
| F-ACC-04 | An unknown, revoked or expired card unlocks nothing, shows "Card not accepted" for 3 s and is recorded. | `_evaluate`, `_notify` | `test_f_acc_04_*` |
| F-ACC-05 | A floor that is neither public nor unlocked is refused as non-permitted (F-CAB-02). | `is_selectable` (verdict); the refusal itself is WP-1 | `test_f_acc_05_*` |
| F-ACC-06 | A guest card unlocks only its listed floors and is rejected after its expiry time. | `Credential.valid_at` | `test_f_acc_06_*` |
| F-ACC-07 (Desirable) | An unlock ends at the 10 s timeout or when the doors begin to close; floors already registered stay registered. | `on_doors_closing`, `_expire` | `test_f_acc_07_*` |
| F-ACC-08 | Several valid cards in one cab within 10 s unlock the union of their floors. | `unlocked_floors` | `test_f_acc_08_*` |
| F-ACC-09 | A staff reload of the table takes effect within 60 s, without a restart. | `reload_table` | `test_f_acc_09_*` |
| F-ACC-10 | No access checks during fire recall, backup evacuation or SERVICE, and never prevent passengers leaving a cab. | `set_card_reader_enabled`; no door or movement commands exist in the module | `test_f_acc_10_*` |
| F-ACC-11 | Record each check with credential id, cab, result and timestamp, and nothing else. | `CheckRecord`, `record` callback | `test_f_acc_11_*` |
| F-ACC-12 | With no valid table at Turn ON, only public floors work, a passenger card shows "Card service unavailable", and staff get an alert. | `load_table`, `_evaluate` | `test_f_acc_12_*` |
| F-ACC-13 | A staff card on the STAFF CREDENTIAL LIST unlocks every floor for 10 s. | `is_staff`, `_evaluate` | `test_f_acc_13_*` |
| N-SEC-02 | Never register a floor outside the permitted floors of the applicable credential. | `is_selectable` | `test_n_sec_02_*` |
| N-SEC-03 | A failed check leaves the Pending Queue unchanged and the button unlit. | Guaranteed by design: access control never touches either | `test_n_sec_03_*` |

---

## [CODE COMPONENTS IN EACH FILE]

### `ec/access.py`

#### Classes

| Class | Kind | Role |
|---|---|---|
| `AccessControl` | main class | One instance for the whole EC. Holds the CREDENTIAL TABLE (shared), plus the unlocks, notices and reader state of each cab. |
| `Credential` | frozen dataclass | One parsed table row: `id`, `type`, `status`, `floors` (Floor Indices), `valid_from`, `valid_until`. `valid_at(moment)` applies the half-open validity period. |
| `CheckRecord` | frozen dataclass | The F-ACC-11 record, with exactly four fields: `credential_id`, `cab_id`, `result`, `timestamp`. |
| `CheckResult` | enum | ACCEPTED, STAFF, UNKNOWN, SUSPENDED, REVOKED, INVALID_STATUS, EXPIRED, UNAVAILABLE. `.unlocks` is true for ACCEPTED and STAFF. |
| `CredentialType` | enum | RESIDENT, GUEST, DELIVERY (Table 5). |
| `CardStatus` | enum | ACTIVE, SUSPENDED, REVOKED (question 10). |
| `CredentialTableError` | exception | Raised for any table that is missing, malformed or fails its checksum. |
| `_Unlock` | private dataclass | One card's unlock in one cab: its floors and its timer handle. |

#### Functions

| Function | Role |
|---|---|
| `canonical_bytes(rows)` | The single byte form that both sides hash. |
| `compute_checksum(rows)` | SHA-256 of `canonical_bytes`, as 64 hex digits. The Building Management Office side, and the tests, use it to build valid tables. |
| `is_mifare_uid(text)` | True for 8 or 14 uppercase hex digits. |
| `normalise_id(raw)` | Reader input → identifier: trimmed, upper case. |
| `parse_credential_table(table, config)` | Validates the whole table and returns `{id: Credential}`, or raises `CredentialTableError`. |

`AccessControl` public methods:

| Method | Called by | Role |
|---|---|---|
| `load_table(table) -> bool` | WP-6 at Turn ON | Loads the table or fails secure with one staff alert. Clears all unlocks. |
| `reload_table(table) -> bool` | WP-6 on a staff reload | Replaces the table at once. If the new table is invalid, the old one is kept and an alert is sent. |
| `present_card(cab, id) -> CheckResult \| None` | `cab.py`, from `controller.on_card_presented` (AUTO / HOLD only) | Runs the check, records it, then unlocks or shows a message. Returns None if the reader is disabled. |
| `is_selectable(cab, floor) -> bool` | WP-1 `cab.py`, on every floor button press | True for a public floor, or for any floor in the union of the cab's live unlocks. |
| `unlocked_floors(cab) -> frozenset` | anyone (display, tests) | That union. |
| `on_doors_closing(cab)` | `cab.py`, when the doors enter Closing | Ends every unlock in the cab (F-ACC-07). |
| `set_card_reader_enabled(cab, on)` | `controller.py` | Switches the reader off for SERVICE, fire recall, backup evacuation and OFF, and back on afterwards. |
| `is_staff(id) -> bool` | `safety.py` (F-FLT-08), `conditions.py` (F-FIR-08), via `controller.py` | The single staff-card check in the EC. |
| `card_service_available` | WP-6, the UI | False while no valid table is loaded. |

#### Concepts to explain

**SHA-256 checksum over canonical JSON.** F-ACC-12's test is "Turn ON with
a corrupted table", so the EC must be able to tell a corrupted table from
a good one.
- The Building Management Office computes a fingerprint of the rows and
  sends it as `checksum`. The EC computes it again on load, and if the two
  differ the table is invalid.
- SHA-256 is that fingerprint: a 64-hex-digit digest in which changing a
  single byte changes everything. It's in Python's standard library
  (`hashlib`).
- A hash covers exact bytes, but the same JSON can be written in many
  ways. *Canonical* JSON fixes one form (sorted keys, no spaces, UTF-8) so
  that both sides hash identical bytes. Without it, a good table
  re-serialised by a different tool would fail.
- **Limit:** this detects *corruption*, not *tampering*. Anyone who edits
  the table can also recompute the hash. Protecting against tampering
  would need a secret key (HMAC) or a digital signature. The SRS asks only
  for "an integrity checksum".

**Mifare UIDs as credential identifiers.** A 13.56 MHz Mifare Classic card
sends a fixed UID of 4 bytes (8 hex digits) or 7 bytes (14 hex digits)
when it is read. The table's `id` column holds that UID. It is the only
personal-adjacent data the EC keeps (F-ACC-11).

**One timer per card.** Each valid read starts its own CARD UNLOCK TIME
timer through `SimulationClock.at()`. The selectable floors are the union
of every live timer's floors, so card A's floors are never extended by
card B's read (question 12).

**Half-open intervals.** "Valid from 08:00 until 18:00" means
`08:00 <= now < 18:00`, and an unlock at t means `t <= now < t + 10 s`.
Consecutive periods then never overlap or leave a gap, and the boundary
instant has exactly one answer (question 11).

**Fail secure.** When unsure, refuse access: never refuse safety.
- An invalid or missing table means only the public floors work.
- An unrecognised status means the card is rejected.
- A malformed row makes the whole table invalid.
- Staff cards are a separate list, so staff can still authenticate and
  reload a good table (DEC-32).

**Why access control issues no door or movement commands.** The module only
answers questions (`is_selectable`) and writes card messages. Because it
has no command it could withhold, it can never stop doors opening or a cab
moving. That is how "never prevent passengers from leaving a cab"
(F-ACC-10) is guaranteed by construction rather than by care.
`test_f_acc_10_access_never_commands_doors_lamps_or_movement` checks that
the only commands ever issued are `set_cab_message`, `play_card_tone` and
`send_staff_alert`.

**Callbacks instead of imports.** `AccessControl` takes the event log
and the cab message arbiter as constructor parameters (`record`,
`show_message`) with harmless defaults. That let WP-4 be finished before
WP-1 and WP-6 existed; `controller.py` now passes
`log.record_access_check` and `cab.set_access_message`, without any edit
to this file.

**Message ownership.** One cab message display is shared by several
modules. Access control remembers what *it* last displayed and only
blanks the display if that text was its own. A message such as OVERLOAD
from the door module is therefore never erased.

**Virtual time only.** Every timer and timestamp comes from
`SimulationClock`. There is no `time.time()` or `datetime.now()` anywhere
in the module (CONTRIBUTING, rule 1). A "6 p.m. expiry" test runs in
milliseconds and gives the same result every time.

#### How components are connected

> The diagrams are Mermaid. GitHub renders them automatically. In PyCharm,
> turn on *Settings → Languages & Frameworks → Markdown → Mermaid*.

**The big picture: who talks to access control, and what it talks to.**
Every module is in `main`. Dashed arrows come from outside the EC.

```mermaid
flowchart LR
    BMO[/"🏢 Building Management Office<br/>CREDENTIAL TABLE + checksum"/]
    READER[/"💳 Card Reader in the cab"/]

    subgraph CALLERS["Who calls access control"]
        direction TB
        CTRL["controller.py<br/>WP-6"]
        CAB["cab.py<br/>WP-1"]
        SAFE["safety.py<br/>WP-2"]
    end

    AC{{"🔐 AccessControl<br/>ec/access.py"}}

    subgraph USES["What access control uses"]
        direction TB
        CLOCK["clock.py<br/>timers, date and time"]
        CONFIG["config.py<br/>PUBLIC FLOORS, CARD UNLOCK TIME,<br/>STAFF CREDENTIAL LIST"]
        EQUIP["equipment.py<br/>cab message, card tone, staff alert"]
        LOG["eventlog.py<br/>WP-6"]
    end

    BMO -.->|"table"| CTRL
    READER -.->|"card read"| CTRL
    CTRL -->|"load_table / reload_table<br/>set_card_reader_enabled"| AC
    CAB -->|"present_card<br/>is_selectable(cab, floor)?<br/>on_doors_closing"| AC
    SAFE -->|"is_staff(id)?"| AC

    AC --> CLOCK
    AC --> CONFIG
    AC --> EQUIP
    AC -->|"record(CheckRecord)"| LOG

    classDef built fill:#d8f3dc,stroke:#2d6a4f,color:#1b4332
    classDef todo fill:#f1f3f5,stroke:#868e96,stroke-dasharray:5 4,color:#495057
    classDef core fill:#ffe8cc,stroke:#e8590c,stroke-width:3px,color:#7f2704
    classDef outside fill:#e7f5ff,stroke:#1971c2,color:#0b3d6b
    class CLOCK,CONFIG,EQUIP,CTRL,CAB,SAFE,LOG built
    class AC core
    class BMO,READER outside
```

**One passenger, step by step.** The usual path: a resident presents a
card and goes to floor 12.

```mermaid
sequenceDiagram
    autonumber
    actor P as Passenger
    participant C as controller.py (WP-6)
    participant A as AccessControl
    participant Cab as cab.py (WP-1)
    participant D as Cab display and speaker
    participant L as Event log (WP-6)

    P->>C: presents card at the Card Reader
    C->>Cab: on_card_presented(cab 1, id)
    Cab->>A: present_card(cab 1, "04A1B2C3D4E5F6")
    A->>A: check table: listed? ACTIVE? within validity?
    A->>L: CheckRecord(id, cab, ACCEPTED, time)
    A->>D: acceptance tone + "Select your floor"
    Note over A: floor 12 unlocked for 10 s (this card's own timer)
    P->>Cab: presses 12
    Cab->>A: is_selectable(cab 1, 12)?
    A-->>Cab: yes
    Cab->>Cab: register 12, light the lamp
    Cab->>A: on_doors_closing(cab 1)
    Note over A: unlock ends, floor 12 stays registered
```

**What each kind of card leads to.** `present_card` follows this path, and
the first box that matches decides the result:

```mermaid
flowchart TD
    START(["present_card(cab, id)"]) --> R{"Card Reader<br/>switched on?"}
    R -- "no: fire recall, SERVICE, OFF" --> IGN["ignored<br/>nothing recorded"]
    R -- yes --> S{"on STAFF<br/>CREDENTIAL LIST?"}
    S -- yes --> STAFF["STAFF<br/>all floors for 10 s"]
    S -- no --> T{"valid CREDENTIAL<br/>TABLE loaded?"}
    T -- no --> UNAV["UNAVAILABLE<br/>'Card service unavailable'"]
    T -- yes --> K{"listed in<br/>the table?"}
    K -- no --> UNK["UNKNOWN"]
    K -- yes --> ST{"status<br/>ACTIVE?"}
    ST -- "SUSPENDED / REVOKED / other" --> BAD["SUSPENDED / REVOKED /<br/>INVALID_STATUS"]
    ST -- yes --> V{"within validity<br/>period now?"}
    V -- no --> EXP["EXPIRED"]
    V -- yes --> OK["ACCEPTED<br/>its floors for 10 s"]

    UNK & BAD & EXP --> NA["'Card not accepted' for 3 s"]

    classDef good fill:#d8f3dc,stroke:#2d6a4f,color:#1b4332
    classDef bad fill:#ffe3e3,stroke:#c92a2a,color:#7d1a1a
    classDef neutral fill:#f1f3f5,stroke:#868e96,color:#495057
    class STAFF,OK good
    class UNAV,UNK,BAD,EXP,NA bad
    class IGN neutral
```

Every result except "ignored" is recorded as a `CheckRecord` (F-ACC-11).

**The same connections as a table.**

| From | Calls | When | Requirement |
|---|---|---|---|
| controller.py (WP-6) | `load_table(table)` | Turn ON | F-ACC-12, F-SYS-01 |
| controller.py (WP-6) | `reload_table(table)` | Staff reload | F-ACC-09 |
| controller.py (WP-6) | `present_card(cab, id)` | Card Reader read | F-ACC-02 … 06, 13 |
| controller.py (WP-6) | `on_doors_closing(cab)` | Doors enter Closing | F-ACC-07 |
| controller.py / conditions.py | `set_card_reader_enabled(cab, on)` | SERVICE, fire recall, evacuation, OFF | F-ACC-10 |
| cab.py (WP-1) | `is_selectable(cab, floor)` | Every floor button press | F-ACC-01, 05, 08, N-SEC-02/03 |
| safety.py (WP-2) | `is_staff(id)` | Staff reset | F-FLT-08, question 20c |
| AccessControl | `record(CheckRecord)` → eventlog.py | Every check | F-ACC-11 |
| AccessControl | `set_cab_message`, `play_card_tone` | Accepted or rejected card | F-ACC-03, 04, 12 |
| AccessControl | `send_staff_alert` | Invalid table at Turn ON or reload | F-ACC-12, question 14 |
| AccessControl | `clock.at`, `clock.now_datetime` | Every timer and timestamp | F-ACC-03, 06 |

Access control never calls doors, movement, lamps or the Pending Queue.
That is why it can never stop a passenger from leaving (F-ACC-10).

### `tests/test_access.py`

| Component | Role |
|---|---|
| `AccessTestCase` | Fixture: cab 1, clock starting 2026-11-12 17:00, default table loaded, one staff card configured. |
| `row()`, `make_table()`, `default_rows()`, `corrupted_table()` | Build tables in the agreed format with a correct (or deliberately broken) checksum. |
| `StubCab` | **Placeholder for WP-1.** Implements only the agreed interface: it asks `is_selectable` and applies F-CAB-02 on a "no". Replace it with the real cab when Member 1's work lands. |
| `_CommandLog` | Wraps the equipment and records every command name (for F-ACC-10). |
| `TestFACC01` … `TestFACC13`, `TestNSEC02`, `TestNSEC03` | One class per requirement. Each test name carries the requirement ID. |
| `TestCredentialTable`, `TestCardDecisions` | `test_decision_qNN_*` for the decisions in open questions 9–20. |

---

## [OUR DECISIONS]

**1. Card technology and the CREDENTIAL TABLE.** The SRS never names an
access-control technology. It does name the building, Vinhomes Ocean
Park, Vietnam (SRS section 1), and from building information outside the
SRS, residential buildings at Ocean Park use 13.56 MHz Mifare smart cards.
We use **13.56 MHz Mifare Classic** as our guideline:
- The credential identifier is the card's fixed UID, 8 or 14 uppercase
  hex digits.
- The CREDENTIAL TABLE is a JSON-style dict with one row per card.
- The table's integrity is checked with **SHA-256 over canonical JSON**.
  That is our own choice, since neither the SRS nor the card technology
  defines it.

(Open question 9.)

**2. STAFF CREDENTIAL LIST kept as the SRS defines it.** The SRS assumes the
list is filled in at deployment, and nothing checks its validity. Staff
cards also can't be revoked without redeploying. Both are potential
security weaknesses (a lost staff card unlocks every floor), but we don't
change the SRS design for now. They are raised with the SRS author. An
empty list is accepted and simply means no staff cards. (Open questions
20a, 20b.)

**3. Card status.** The SRS's Table 5 has no status column, although
F-ACC-02 requires "not revoked". We add a required `status` field with
the values **ACTIVE**, **SUSPENDED** and **REVOKED**. Only ACTIVE cards
are accepted. Any other value is rejected as INVALID_STATUS, so the check
fails secure. (Open question 10.)

**Further decisions** (accepted as a batch and recorded in
`docs/open-questions.md`):

| # | Decision |
|---|---|
| 11 | Half-open time intervals. Expiry is checked at the read, and a started unlock runs its full 10 s. |
| 12 | One timer per card. Presenting the same card again restarts only its own timer. |
| 13 | A rejected card doesn't cancel a running unlock. |
| 14 | A revocation affects future reads only. An invalid reload keeps the previous table and alerts staff. |
| 15 | "Doors begin to close" = the EC commanding the doors closed. A reopen doesn't restore the unlock. |
| 16 | "Select your floor" while unlocked; rejection notices for 3 s; access never erases another module's message. |
| 17 | Card reads while the reader is disabled are ignored and not recorded. |
| 19 | One alert per Turn ON or failed reload; staff list wins; UNAVAILABLE reads are recorded. |
| 20c | `AccessControl.is_staff()` is the EC's only staff check. |
| 20d | Staff reads are recorded with result STAFF. |

**Left for other packages:**
- Item 18 (re-pressing a floor that is registered but no longer unlocked)
  belongs to WP-1.
- Reload authorization (adding a credential id to
  `on_credential_table_reload`) waits until WP-6 is done.
- Message precedence across modules (F-CAB-26) needs an arbiter in
  WP-1/WP-6, which can be plugged in through `show_message`.

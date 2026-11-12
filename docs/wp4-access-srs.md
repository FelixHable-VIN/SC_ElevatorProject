# WP-4 Floor Access Control — source requirements

Verbatim excerpts (pdftotext, layout preserved) from Group 1's SRS, the spec Team 4 is implementing.
Owner file: `ec/access.py`. Covers F-ACC-01–13, N-SEC-02/03. Project rules and scope: `docs/build-plan.md`.

## 3.1.3 Software Interfaces — CREDENTIAL TABLE
```

The EC does not require an external database, cloud service, or credential-management platform
during normal operation. It exchanges the data in Table 5 with the Building Management Office,
which administers credentials outside the EC.

Data                   Direction      Content

CREDENTIAL             To EC          Credential identifier, type (resident, guest, delivery), permitted
TABLE                                 floors, validity period and an integrity checksum; loaded at Turn
                                      ON and on an authorized staff reload

HOLIDAY                To EC          Dates on which rush-hour operation is not applied
CALENDAR

Staff alerts           From EC        Cab, condition and time when a cab goes out of service, a
                                      request waits too long or a log export fails

Event-log export       From EC        New event records, sent at least every LOG EXPORT
                                      INTERVAL


                       Table 5. Data exchanged with the Building Management Office

The EC shall use the current CREDENTIAL TABLE when evaluating Resident Cards and guest or
delivery credentials. Staff cards are checked against the STAFF CREDENTIAL LIST, a
deployment-time parameter kept separately so that staff can still authenticate when the
CREDENTIAL TABLE is missing or invalid.
```

## 3.2.9 Floor Access Control (F-ACC-01 – F-ACC-13)
```
3.2.9 Floor Access Control

Floor access is checked inside each cab. A Resident Card or guest credential presented at the cab’s
Card Reader unlocks the floors that the credential permits, while PUBLIC FLOORS can be selected
without a credential. The EC does not issue, register or revoke credentials; it checks them against the
CREDENTIAL TABLE supplied by the building management office (Appendix B, DEC-06).

 ID               Priority      Requirement                                       Acceptance criterion

 F-ACC-01         Vital         The EC shall accept a Floor Stop Request          No card presented, press 1:
                                for a floor in PUBLIC FLOORS (default             the Floor Stop Request is
                                B1 and 1) without a credential.                   registered.

 F-ACC-02         Vital         When a credential is presented at a cab’s         Present a listed, unexpired
                                Card Reader, the EC shall check it against        Resident Card: the check
                                the CREDENTIAL TABLE within 0.5 s.                result is available within 0.5
                                A credential is valid only if it is listed, not   s.
                                revoked and within its validity period.

 F-ACC-03         Vital         On a valid credential, the EC shall unlock        Card permitting floor 12:
                                that credential’s permitted floors in that        floor 12 can be selected
                                cab for CARD UNLOCK TIME (default                 within 10 s; after 10 s without
                                10 s), sound a short acceptance tone and          a selection, pressing 12 is
                                display “Select your floor”.                      rejected.

 F-ACC-04         Vital         On an unknown, revoked or expired                 Present an expired guest
                                credential, the EC shall unlock no floors,        credential: no floor is
                                display “Card not accepted” for 3 s and           unlocked, the message is
                                record the attempt.


                                                                                                            41
ID         Priority    Requirement                                     Acceptance criterion

                                                                       shown for 3 s and the attempt
                                                                       is recorded.

F-ACC-05   Vital       A press of a floor request button for a floor   No card presented, press 15:
                       that is neither in PUBLIC FLOORS nor            “floor not permitted” is
                       currently unlocked shall be handled as a        shown and no request is
                       non-permitted floor (F-CAB-02).                 registered.

F-ACC-06   Vital       A guest credential shall unlock only the        Guest credential for floor 9
                       floors listed for it in the CREDENTIAL          expiring at 18:00: accepted at
                       TABLE, and the EC shall reject it after its     17:59 for floor 9 only;
                       expiry time.                                    rejected at 18:01.

F-ACC-07   Desirable   An unlock shall end when CARD                   Present a card, select 12, let
                       UNLOCK TIME expires or when the                 the doors close: 12 stays
                       doors begin to close, whichever is earlier.     registered; pressing 14 is
                       Floor Stop Requests registered during the       rejected until a new valid
                       unlock shall remain registered.                 read.

F-ACC-08   Vital       When several valid credentials are              Card A (floor 5) and card B
                       presented in the same cab within CARD           (floor 9) within 10 s: both 5
                       UNLOCK TIME, the EC shall unlock the            and 9 can be selected.
                       union of their permitted floors.

F-ACC-09   Vital       The EC shall apply an updated                   Revoke a card and reload the
                       CREDENTIAL TABLE within 60 s of an              table: the card is rejected
                       authorized staff reload, without restarting.    within 60 s.

F-ACC-10   Vital       Floor-access checks shall not apply to fire     Activate the Fire Alarm:
                       recall, backup evacuation or SERVICE            recall proceeds without any
                       handling, and shall never prevent               credential (F-FIR-06).
                       passengers from leaving a cab.

F-ACC-11   Vital       The EC shall record each credential check       Present a card: the event
                       with the credential identifier, cab, result     record contains only the
                       and timestamp, and shall not store              identifier, cab, result and
                       personal data beyond the credential             time.
                       identifier.

F-ACC-12   Vital       If no valid CREDENTIAL TABLE is                 Turn ON with a corrupted
                       available at Turn ON, the EC shall start        table: service starts, B1 and 1
                       passenger service with only PUBLIC              can be selected, a resident
                       FLOORS selectable by passengers, display        card unlocks nothing, and an
                       “Card service unavailable” when a               alert is sent.
                       passenger card is presented, and send a
                       staff alert.




                                                                                                     42
 ID            Priority      Requirement                                    Acceptance criterion

 F-ACC-13      Vital         A staff card on the STAFF CREDENTIAL           Present a staff card in HOLD
                             LIST shall unlock all floors in that cab for   and press 18: the request is
                             CARD UNLOCK TIME.                              registered.
```

## 3.5.4 Security (N-SEC-02, N-SEC-03)
```
                               credential-restricted Floor Stop Request for     floors 1 and 12 and press floor
 N-SEC-02         Vital
                               a floor outside the permitted floors of the      15. No Floor Stop Request for
                               applicable credential.                           floor 15 is registered.


                               A failed floor-access check shall not            Select a non-permitted floor.
 N-SEC-03         Vital        modify the cab's Pending Queue or                The queue is unchanged and
                               illuminate the rejected floor request button.    the button remains unlit.
```

## Parameters (Table 6, access rows)
```
HOLD TIMEOUT        15 min                   5-60 min                   F-MOD-18

PUBLIC FLOORS       B1, 1                    Any set of floors          F-ACC-01

CARD UNLOCK TIME    10 s                     5-30 s                     F-ACC-03

CREDENTIAL TABLE    Provided by building     Loaded at Turn ON and on   F-ACC-02
                    management               staff reload

STAFF CREDENTIAL    Set at deployment        Staff card identifiers     N-SEC-02,
LIST                                                                    F-ACC-13
```

## UC-15 Check floor access
```
4.16 UC-15 Check floor access

 Field                   Content

 Goal in Context         The EC decides whether a floor selected inside a cab is permitted for the
                         passenger, using the credential presented at the cab’s Card Reader.

 System                  Group Elevator Controller (EC)

 Pre-Condition           The EC is ON; the cab is in AUTO or HOLD.



                                                                                                 68
 Field                   Content

 Primary Actor           Passenger (resident, guest or delivery)

 Secondary Actors        Card Reader

 Trigger Event           A credential is presented at the Card Reader, or a floor request button is
                         pressed (included by UC-03).

 Main Success Scenario   1. [Passenger] presents a Resident Card or guest credential at the Card
                         Reader.
                         2. EC checks the credential against the CREDENTIAL TABLE within 0.5 s
                         (F-ACC-02).
                         3. EC unlocks the credential’s permitted floors for CARD UNLOCK TIME
                         and shows “Select your floor” (F-ACC-03).
                         4. [Passenger] presses an unlocked floor request button.
                         5. EC accepts the floor, and UC-03 continues with registration (F-CAB-01).
                         6. EC records the credential check (F-ACC-11).

 Scenario Extensions     2a. Unknown, revoked or expired credential: EC shows “Card not accepted”
                         for 3 s (F-ACC-04).
                         4a. Floor not permitted: EC shows “floor not permitted” (F-ACC-05,
                         F-CAB-02).
                         4b. CARD UNLOCK TIME expires before a selection: the floors are locked
                         again (F-ACC-07).

 Scenario Variations     V1. Public floor (B1 or 1): accepted without a credential (F-ACC-01).
                         V2. Guest or delivery credential: only its listed floors are unlocked, until its
                         expiry time (F-ACC-06).
                         V3. Several passengers present cards: the union of their floors is unlocked
                         (F-ACC-08).

 Related Requirements    F-ACC-01 to F-ACC-11, F-CAB-02, F-INT-04, N-SEC-02, N-SEC-03,
                         N-USE-02
```

## Appendix B — DEC-06 / DEC-07
```
 DEC-06      Credential data      The building management office issues, registers      2.1, 2.6, 3.1.3,
                                  and revokes credentials outside the EC. The EC        3.2.9
                                  receives the result as the CREDENTIAL TABLE
                                  (credential ID, type, permitted floors, validity
                                  period), loaded at Turn ON and on an authorized
                                  staff reload.

 DEC-07      Floor access         PUBLIC FLOORS are B1 and 1. CARD                      F-ACC-01 to
                                  UNLOCK TIME is 10 s. Guest and delivery               F-ACC-07
                                  credentials carry their own permitted floors and
                                  expiry time.

 DEC-08      Door timing          PERIOD TIME is 5 s (5-20 s), DOOR MINIMUM             F-DR-01,
```

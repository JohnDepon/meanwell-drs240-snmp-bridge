# Wiring the DRS-240-24 to the Waveshare USB-to-RS485 adapter

For the cable itself, start with the drawn version:
[`wiring-diagram.md`](wiring-diagram.md) shows which coloured Waveshare lead
goes to which RJ45 pin, and which end of the plug is pin 1. This file is the
reference behind it — pinouts, termination, multi-drop wiring and the CN1
address straps.

Vendor documents, since neither is redistributed in this repo:
[DRS-240 datasheet](https://www.meanwell.com/Upload/PDF/DRS-240/DRS-240-spec.pdf) ·
[DRS Series instruction manual](https://www.meanwell.com/Upload/PDF/DRS-240,480.pdf) ·
[Waveshare USB TO RS232/485 (C) wiki](https://www.waveshare.com/wiki/USB_TO_RS232/485_(C))

## First: you do not need the cable in that photo

The cable in the MEAN WELL drawing (RJ45 on one end, two 10-pin HRS DF11-10DS
connectors on the other, labelled SBP#2) is the programming cable for the
**SBP-001 smart programmer**, and the SBP-001 only works with the CANBus
variants — the datasheet says so twice: *"The SBP-001 only supports CANBus
version (DRS-240-xxCAN)"*.

Your unit is a **DRS-240-24**. In MEAN WELL's model encoding, a blank suffix
means **built-in MODBus**; `CAN` means CANBus. So you have the Modbus model,
you are not using the SBP-001, and the DF11 end of that cable is irrelevant to
you.

What you actually need is three wires from the RJ45 to the adapter's screw
terminals.

## The DRS-240 RJ45 pinout

From the datasheet, *Terminal Pin No. Assignment (RJ45)*:

| RJ45 pin | Function | Notes |
|---|---|---|
| 1–5 | NC | "Retain for future use" — leave unconnected |
| **6** | **D− / DB** | RS-485 inverting line (Modbus B / D0) |
| **7** | **D+ / DA** | RS-485 non-inverting line (Modbus A / D1) |
| **8** | **GND-AUX** | Signal ground, **isolated** from the +V/−V output terminals |

Pin 1 is the one nearest the latch-side edge as drawn in the datasheet; on the
socket the numbering runs 1 at the top to 8 at the bottom.

## The Waveshare USB TO RS232/485 (C)

It presents a 4-pin cable with a female crimp connector, labelled:

| Waveshare | Meaning |
|---|---|
| `5V` | 5 V out — **do not connect** |
| `GND` | Signal ground |
| `A+/TX` | RS-485 A+ (in RS-485 mode) |
| `B-/RX` | RS-485 B− (in RS-485 mode) |

Set the mode toggle switch to **RS485**. Enable the **120R** termination
switch — you are one end of the bus (see below).

## The connection

| DRS-240 RJ45 | Signal | Waveshare terminal |
|---|---|---|
| pin 7 | D+ / DA | `A+/TX` |
| pin 6 | D− / DB | `B-/RX` |
| pin 8 | GND-AUX | `GND` |
| — | — | `5V` — leave disconnected |

The manual states this directly: *"Connect the DATA+ / DATA− pins of the master
to the corresponding DA (PIN 7) and DB (PIN 6) pins of the RJ45 connector on
the supply. It is recommended to establish a common ground for the
communication system to increase its communication reliability by using
GND_AUX (PIN 8)."*

### Making the cable

Two rules decide whether this link works, and both are about the cable, not
the software:

1. **D+ and D− must be the two conductors of one twisted pair.**
2. **GND-AUX takes a wire from a different pair.**

RS-485 is differential: the receiver reads only the difference between D+ and
D− and ignores whatever both share. That rejection is the whole reason RS-485
survives electrically noisy places, and it only works if both conductors pick
up the *same* interference. Twisting is what guarantees that — each wire
spends half its length in each position, so an incoming field hits both
equally and cancels in the difference.

> **Do not build this from a ready-made patch lead.** A straight-through patch
> cable is wired pin-to-pin on T568B colours, which puts pin 6 on the **green**
> pair (twisted with pin 3) and pin 7 on the **brown** pair (twisted with pin
> 8). The DRS-240 fixes D− on pin 6 and D+ on pin 7, so any off-the-shelf
> patch lead splits the differential pair across two pairs *by construction* —
> D− twisted against a dead conductor, D+ against ground. You cannot patch
> around it; the mapping is inside the cable. The result is two independent
> aerials feeding a differential receiver.

Plain untwisted hook-up wire is worse still: it has no cancellation at all.
It can work on a short bench run in a quiet room, and it fails badly anywhere
with real RF about (see [High-RF sites](#high-rf-and-electrically-hostile-sites)).

#### You only need one RJ45 end per cable

The Waveshare side is screw terminals, so that end is bare conductors. Only
the supply end needs a plug — and you choose what lands on pins 6 and 7:

| RJ45 pin | Signal | Use a conductor from | Example (Cat5e) |
|---|---|---|---|
| **7** | D+ / DA | one twisted pair … | blue |
| **6** | D− / DB | … the *other half* of that same pair | white/blue |
| **8** | GND-AUX | any other pair | brown |

Any pair will do — blue is simply the easiest to keep track of. Cut back and
insulate the remaining conductors; do not leave them shorted together.

#### Three ways to make that end, laziest first

1. **RJ45 screw-terminal breakout adapter.** A small board with an RJ45 plug
   on one side and eight screw terminals on the other. No crimp tool, no
   soldering, and the terminals give you somewhere to land the terminating
   resistor. Search for "RJ45 to screw terminal breakout".
2. **RJ45 keystone jack.** Punch the cable down with your own pin mapping,
   punch the resistor across 6 and 7, then a short stub patch lead to the
   supply. Needs a punch-down tool.
3. **Crimp your own plug**, resistor tucked inside the shell alongside the pin
   6 and pin 7 conductors. Cheapest in parts, fiddliest in practice, and the
   one with a trap in it — see below. Use shielded plugs for FTP.

> **The Waveshare's leads are stranded, and an ordinary RJ45 plug is not made
> for stranded wire.** The contacts in a plug sold for patch panels and wall
> runs are shaped to straddle a single solid core and bite into it. Crimped
> onto stranded conductors they usually catch a few strands off to one side:
> the joint passes a continuity test on the bench, then walks out of contact
> later under vibration or thermal cycling. This is the most common way to
> build an intermittent link out of otherwise correct wiring, and it is easy
> to do here because the adapter's flying leads invite a plug straight onto
> them.
>
> If you crimp, buy plugs **explicitly rated for stranded conductors** — a
> different part from the solid-core ones, usually the same price. **Do not
> tin the ends first:** solder cold-flows under the contact pressure and the
> fault comes back weeks later, which is far worse to chase the second time.
>
> The screw-terminal breakout avoids the whole problem, which is why it is
> first on the list: stranded wire under a screw is what stranded wire wants.

### If it does not talk

Read the symptom before you touch anything — silence and corruption have
different causes:

| Symptom | Likely cause |
|---|---|
| `probe` finds nothing, ever, no errors at all | A+/B− swapped, or no power to the supply |
| Works for minutes, then total silence for minutes, then works again | A marginal contact — see below |
| CRC errors, garbled strings, wrong function codes | Signal integrity — cable, topology or termination |
| Two supplies answering as one, CRC errors | Both left at the factory `0x83` |

If `drs240 probe` finds nothing, **swap A+ and B− first**. RS-485 polarity
labelling is inconsistent across the industry and a reversed pair produces
exactly this symptom — silence, no errors. It cannot damage anything.

If instead you get *replies that are corrupt rather than absent* — CRC
mismatches, fragments of a readable model name, function codes that are really
payload bytes — the bus is delivering bytes with the wrong bits in them. That
is a physical-layer fault, and no amount of `retries` will fix it: a poll
cycle is roughly a dozen transactions, so even a 90 %-good link completes only
about a third of its cycles. Go and look at the cable.

There is a third signature, and it is the one that wastes the most time
because it looks like software: the link **works perfectly, then goes
completely silent for minutes, then works perfectly again**, with nothing in
between. Not one corrupt byte, and the supply's nameplate reads cleanly
whenever it is up. That pattern is mechanical. Noise produces garbage, and a
wiring error never works at all; only a contact does both perfect and
absolutely dead. The usual cause is a stranded conductor in a solid-core RJ45
plug (above), and the usual trigger is the supply's own heat cycling the
joint — a DRS-240 at half load runs an internal temperature near 60 °C.

The test takes one second and is not arguable: **wiggle the plug while
watching the log.**

```bash
journalctl -u drs240d -f -o short-iso
```

If it recovers the moment you touch it, stop looking at the software. Do not
accept a continuity test as proof afterwards — a bad crimp passes one. Re-run
the wiggle test on the repaired cable instead.

## More than one DRS-240 on the bus

RS485 is a multi-drop bus, and the bridge polls up to four supplies through a
single adapter. Wire them as a daisy chain, not a star:

**A DRS-240 has only one RJ45 jack, so the chain cannot loop in and out of
it.** You need a junction next to each supply except the last, and a small
**terminal block** (WAGO lever nuts or a DIN screw block) is far easier than
RJ45 couplers:

```
  Waveshare              junction by "a"            DRS-240 "b"
  120R switch ON         (terminal block)           far bus end
  ┌──────────┐                  │                  ┌───────────┐
  │ A+  ──────┼──── blue ───────┼──── blue ────────┼─ pin 7    │
  │ B-  ──────┼──── white/blue ─┼──── white/blue ──┼─ pin 6    │  120 Ω
  │ GND ──────┼──── brown ──────┼──── brown ───────┼─ pin 8    │  across 6-7
  └──────────┘                  │                  └───────────┘
   one bus end                  └── stub, under 20 cm
                                    └─ pins 7 / 6 / 8 ─> DRS-240 "a"
```

Keep D+ and D− on one twisted pair the whole way, through the junction and
on to the next supply — the pair must stay a pair, not just at the ends.

Every supply is a tap on the same pair, and each one hangs off a **stub**.
Keep stubs under about 20 cm: a long stub is a reflection the terminators
cannot absorb. A "Y" — one cable from the adapter splitting into two equal
legs — is not a bus; it is two long stubs and no defined ends, which leaves
nowhere correct to terminate. Convert it to a chain.

Each supply also needs **its own address**, strapped on CN1 (see below). Two
left at the factory `0x83` answer the same request simultaneously, and the
collision surfaces as CRC errors rather than anything that says "duplicate
address".

## Termination

The manual recommends 120 Ω at **both** ends, and there are two separate
reasons to fit it. Being clear about which one applies to you saves chasing
the wrong fault:

- **Reflections.** This is the textbook reason, and on a short bus it is the
  weaker one. A signal travels about 5 ns per metre, so a 3 m leg is a 30 ns
  round trip against an 8.7 µs bit period at 115200 — reflections have long
  since settled before the bit is sampled. Below roughly 10 m, missing
  terminators are unlikely to be what is breaking you.
- **Noise immunity.** This one matters at any length. An unterminated line is
  high-impedance, so interference coupled into it develops a large voltage.
  Terminate both ends and the line sits at about 60 Ω, where the same induced
  current produces far less voltage. **On an electrically hostile site,
  terminate even a two-metre bus** — you are fitting the resistors for this
  reason, not for the reflections.

How to fit them:

- **Adapter end:** flip the 120R switch on the Waveshare to ON.
- **Far end:** the DRS-240 has no internal terminator. Fit a 120 Ω resistor
  (¼ W; 5 % tolerance is fine) across RJ45 pins 6 and 7 of the **last** supply
  in the chain. If you built the cable end on a screw-terminal breakout, just
  screw the resistor across terminals 6 and 7; otherwise it goes in the plug
  shell, a keystone jack, or an inline coupler. The resistor sits in parallel
  with the supply's receiver, which is high-impedance, so it terminates the
  line correctly.

Terminate the two ends only; a terminator on a middle unit just loads the bus.

There is a drawing of both ends, and of the resistor on a screw-terminal
breakout, in [`wiring-diagram.md`](wiring-diagram.md#termination).

Keep the cable away from the AC input and the battery leads, and do not run it
in the same bundle as anything switching hard.

## High-RF and electrically hostile sites

Transmitter parks, industrial plant, anywhere with big switching loads or a
site earth that carries real current. The bridge has been run at an antenna
park carrying FM, TV, GSM and 5G, and the lessons were expensive:

**Symptoms.** Not silence — *corruption*. Every request gets an answer, the
replies are the right length, and the bits inside them are wrong. You will see
CRC mismatches, "unexpected function code" where the byte is really part of a
string payload, and fragments of a readable model name. An idle bus can be
perfectly quiet while a driven one is unusable, because the receiver's
failsafe bias holds the line firmly when nobody is transmitting.

**What actually fixed it, in order of effect:**

1. **Shielded twisted pair, D+ and D− on one pair.** Cat5e FTP is adequate;
   proper 120 Ω RS-485 cable (Belden 9841, 3105A) is better. This is the big
   one — untwisted conductors have no common-mode rejection at all, and a few
   metres of parallel wire is an efficient aerial at VHF and UHF.
2. **An isolated RS-485 adapter.** GND-AUX on pin 8 bonds the Pi's ground to
   the supplies', and a site earth system can carry substantial RF current.
   Isolation breaks the loop and protects the hardware.
3. **A real daisy chain**, not a Y, with short stubs.
4. **Terminate both ends**, for the noise-immunity reason above.
5. **Shield earthed at the adapter end only** — earthing both ends invites
   current to flow through the shield.
6. **Ferrite clamps** at both cable ends; route away from feeder runs and
   cross them at right angles.

**What does not help:** raising `retries`. A poll cycle is roughly a dozen
Modbus transactions, so cycle success is the per-transaction rate raised to
the twelfth power. On a badly corrupted link no retry count recovers it, and
on a healthy one the default `retries = 2` is already plenty.

## Serial parameters

Fixed by the DRS-240 and not adjustable:

| | |
|---|---|
| Protocol | Modbus RTU |
| Baud rate | 115200 |
| Data bits | 8 |
| Parity | None |
| Stop bits | 1 |
| Flow control | None |
| Min. request period | 50 ms |
| Max. response time | 12.5 ms |

## Slave address

The Modbus slave ID is `0x8X`, where `X` is a two-bit address strapped on
**CN1**, the 8-pin "force button" header. The datasheet calls it CN1 and the
instruction manual calls the same connector CN12; they are one and the same.

| CN1 pin | Signal |
|---|---|
| 1 | 3.3 V |
| 2 | GND |
| 3 | RTH+ (battery temperature sensor) |
| 4 | RTH− |
| **5** | **A0** |
| **6** | **A1** |
| 7, 8 | Open: normal. Shorted: force start |

> **The manual contradicts itself about which pin is which.** In its CN12
> table the Function column reads `A0` for pin 5 and `A1` for pin 6 — as
> above, and as the datasheet has it — but the Description column on those
> same two rows reads *"Address line(A1)"* for pin 5 and *"Address line(A0)"*
> for pin 6. Two sources back the table above, so it is the one to trust, but
> do not stake anything on the predicted address: strap a pin, then run
> `drs240 probe` and use what answers. Getting `0x81` where you expected
> `0x82` costs you nothing — both are valid and distinct.

Each address line reads **1 when open** and **0 when shorted to GND**
(§5.4.1.2 of the manual), and the device number is `A1 × 2 + A0`:

| A1 | A0 | Device | Slave ID |
|---|---|---|---|
| 0 | 0 | 0 | `0x80` |
| 0 | 1 | 1 | `0x81` |
| 1 | 0 | 2 | `0x82` |
| 1 | 1 | 3 | **`0x83`** |

With CN1 unconnected — how the unit ships — both lines float high, so the
address is device 3 and **the slave ID is `0x83` (131 decimal)**. That is the
default for a single supply, and it is the ID used in every worked example in
MEAN WELL's manual. `drs240 probe` scans all four regardless.

**With more than one supply on the bus, every one after the first has to be
strapped.** Two bits means four addresses, so four DRS-240s is the hard limit
and there is no `0x84`. A workable convention is to leave the first unit as it
ships and work downwards:

| Supply | Strap | Slave ID | Unit file |
|---|---|---|---|
| first | nothing — as shipped | `0x83` | `units/a.conf` |
| second | A0 (pin 5) to GND | `0x82` | `units/b.conf` |
| third | A1 (pin 6) to GND | `0x81` | `units/c.conf` |
| fourth | A0 and A1 to GND | `0x80` | `units/d.conf` |

Put each supply's address in its own unit file as `[modbus] slave_id`, then
confirm the bus two ways: `drs240 probe` should list one line per supply, and
`drs240 units` prints the addresses the bridge will actually use.

### Changing the address, step by step

Strapping is the only way. The manual is explicit — *"Slave ID is set by CN12
(A0~A1)"* — there is no address register, which is why `drs240 set` cannot
write it and why `_WRITABLE` in `cli.py` does not list it.

1. **Kill the power properly: unplug the mains *and* disconnect the battery.**
   This is a DC UPS. With the battery still on its terminals the unit goes on
   running and CN1 pin 1 stays at +3.3 V.
2. Link **CN1 pin 5 (A0) to CN1 pin 2 (GND)** for the second supply. See the
   table above for the third and fourth.
3. **Leave pins 7 and 8 alone.** Shorting that pair is *force start*. And keep
   everything off pin 1, which is the 3.3 V rail — bridging it to pin 2 is a
   dead short across the supply's own logic rail.
4. Power up with **only this supply on the bus** and run `drs240 probe`. It
   scans all four addresses, so it reports what the unit actually became
   rather than what you intended.
5. Put that value in the supply's unit file as `[modbus] slave_id`, re-run
   `install.sh`, and restart `drs240d`.
6. Reconnect every supply. `drs240 probe` should now list one line each, and
   `drs240 units` should agree with it.

### Making the strap

CN1 is **8 positions, 4 rows × 2 columns**, odd pins in one column and even in
the other:

```
   2   1          1  3.3 V        5  A0
   4   3          2  GND          6  A1
   6   5          3  RTH+       7,8  open  = normal
   8   7          4  RTH−            short = force start
```

Pins 2 and 5 are **diagonal, two rows apart**, so no jumper shunt will bridge
them. You need crimped leads with the link made outside the housing.

The mating part, from both documents:

```
JS-2008R-4*2-T or equivalent
```

"or equivalent" is MEAN WELL's own wording, and worth taking them up on: there
is no manufacturer page for `JS-2008R` to be found. The `2008` is the usual
industry designation for a **2.00 mm** pitch wire-to-board wafer family — CJT's
A2008 series has exactly the matching dual-row `A2008H-2x4P` housing — but
that is inference from the part-number convention, not a datasheet for this
exact part. **Check the pitch against a scrap of 0.1" (2.54 mm) header before
ordering**; the difference is obvious side by side.

So: a 2×4 (8-way) dual-row crimp housing in whichever pitch you measure, plus
loose crimp contacts, which housings are normally sold without. Only positions
2 and 5 need populating — plus 3 and 4 if you ever fit the battery NTC, which
shares this connector and turns `upsBatteryTemperature` from a fixed value
into a real reading.

## Safety notes

- GND-AUX on pin 8 is isolated from the DC output terminals. Do not bond it to
  −V "to be safe" — that defeats the isolation the design gives you.
- The RJ45 socket is on the low-voltage face of the unit, but the terminal
  blocks a few centimetres away carry mains. Make the cable up with the supply
  **unplugged**.
- Nothing in the RS485 wiring needs the CN1 header. Leave it alone unless you
  are strapping addresses or fitting the battery NTC.
- If you are in CN1: pins 7–8 are force start, and pin 1 is +3.3 V. Short
  either by accident and you get a supply that will not behave, or a dead
  logic rail. Work on it with the mains unplugged **and** the battery
  disconnected — on a DC UPS the battery alone keeps everything live.

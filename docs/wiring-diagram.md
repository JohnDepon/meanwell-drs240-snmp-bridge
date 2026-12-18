# RJ45 to Waveshare USB‑RS485

MEAN WELL DRS-240-24 · Modbus RTU · 115200 8N1

Three conductors carry the whole link. The fourth — the red 5 V lead — stays
disconnected.

> This is the GitHub-readable version of
> [`wiring-diagram.html`](wiring-diagram.html), which is the same content laid
> out for printing. The figures below are the same SVGs lifted out of it;
> GitHub strips inline `<svg>` from Markdown, so they live in
> [`img/`](img/) and are referenced as images.

## The cable

![RJ45 plug on the left with pins 1 to 8. Pins 1 to 5 are unused. Pins 6 and 7 are the two conductors of one twisted pair: pin 6 carries white/blue to the adapter's yellow lead, pin 7 carries blue to the adapter's blue lead. Pin 8 carries brown, from any other pair, to black. The adapter's red 5 V lead is marked do not connect.](img/rj45-to-waveshare.svg)

Only the bottom three RJ45 pins are used; pins 1–5 are marked "retain for
future use" in the datasheet and stay empty. The join can be crimped DuPont
pins, solder and heatshrink, or a small terminal block — the Waveshare leads
end in female crimp housings, so male pins on the cable side make it
reversible.

## The mapping

**Four wires, three connections**

| Waveshare lead | Adapter signal | RJ45 pin | DRS-240 signal | Conductor to use |
|---|---|---|---|---|
| 🟡 Yellow | B− / RX | **6** | D− / DB | White/Blue — one half of a pair |
| 🔵 Blue | A+ / TX | **7** | D+ / DA | Blue — the *other half of that same pair* |
| ⚫ Black | GND | **8** | GND-AUX | Brown — any other pair |
| 🔴 Red | 5 V | — | *not connected* | — |

> **Pins 6 and 7 must be the two conductors of one twisted pair.** Any pair
> will do — blue is just easy to keep track of. This is the single most
> important thing on the page, and it is why you **cannot use a ready-made
> patch lead**: a straight-through cable is wired pin-to-pin on T568B colours,
> which lands pin 6 on the green pair and pin 7 on the brown pair, splitting
> the differential signal across two pairs. RS-485 rejects interference only
> when both conductors pick it up equally, and only a pair does that.
>
> You need just one RJ45 plug per cable — the Waveshare end is screw
> terminals — so terminate that end yourself and choose the mapping. See
> [`WIRING.md`](WIRING.md#making-the-cable) for three ways to do it.

## Orientation

**Which end is pin 1**

![An RJ45 plug seen from the contact face with the latch pointing away. Pins number 1 to 8 from left to right. The colours below each pin are the standard T568B order - white/orange, orange, white/green, blue, white/blue, green, white/brown, brown - shown only to help orient the plug, not to say which conductor to use. Pins 6, 7 and 8 are highlighted as the three pins in use.](img/rj45-pin1-orientation.svg)

The colours under each pin are the standard **T568B** order, shown only to
help you orient the plug: if you hold a factory patch lead the same way, pin 1
is white/orange and pin 8 is solid brown, so if brown is on your left you are
looking at the plug mirrored.

**They are not the conductors to use.** Pins 6, 7 and 8 are the three *pins*
you need, but you choose which conductors land on them when you terminate the
plug — one twisted pair across 6 and 7, anything else on 8.

## Before you plug in

**Set both switches on the adapter**

| Switch | Set to | Why |
|---|---|---|
| Mode selection | **RS485** (not RS232) | Ships in either position. In RS232 the same four wires carry TXD and RXD instead, and the PSU will never answer. |
| Termination | **120R** (not NC) | You are one end of the bus. The resistor lowers the line impedance, which cuts the voltage that interference develops across it — worth having at any length. |

## Termination

**Where the 120 Ω actually goes**

![The RS-485 bus seen end to end, showing where its two terminators go. At the left the Waveshare adapter has its own 120 ohm terminator built in, switched in with the 120R switch; it is a switch, not a resistor you fit. Three conductors leave it: white/blue for pin 6 (D minus), blue for pin 7 (D plus) and brown for pin 8 (ground). Part way along, a terminal block junction lands all three and a short stub, kept under 20 centimetres, drops off to the first DRS-240; that supply gets no resistor. The run continues to the last DRS-240 at the far end, and a 120 ohm resistor is fitted across the white/blue and blue conductors, that is RJ45 pins 6 and 7, right at it. A close-up below shows the same resistor screwed across terminals 6 and 7 of a screw-terminal breakout on the RJ45 lead, with terminal 8, ground, left alone.](img/bus-termination.svg)

Two terminators, one at each end of the bus, and nothing in between. At the
adapter it is the **120R switch** — there is nothing to solder. At the far
supply it is a real **120 Ω resistor across pins 6 and 7**, the two halves of
the signal pair; pin 8 is ground and takes nothing. A supply hanging off a
stub part way along the chain gets no resistor at all.

## Details that bite

**Four things worth knowing**

**Blue is the positive one.** Waveshare uses **blue for A+** and **yellow for
B−**. Most people assume the warmer colour is positive and wire it backwards.
It is printed on the adapter body next to the LEDs if you want to check.

**Leave the red lead alone.** It is a 5 V output from the adapter, and nothing
on the DRS-240 wants it. Touching it to pin 8 shorts 5 V to ground and trips
the adapter's self-recovery fuse. Cut it back and **insulate the end** rather
than leaving bare copper in the bundle.

**If nothing answers, swap the pair.** Reversed RS485 polarity fails
**silently** — no errors, just no replies. Swap blue and yellow before
suspecting anything else. It cannot damage either end.

**Silence and corruption are different faults.** No replies at all points at
polarity, power or address. Replies that arrive *corrupt* — CRC errors,
half-readable model names, function codes that are really payload bytes —
point at the cable: untwisted conductors, a split pair, a Y instead of a
chain, or missing terminators. Retries cannot fix that; a poll cycle is about
a dozen transactions, so a link has to be nearly clean to complete one.

**Termination at the PSU end.** The DRS-240 has no internal terminator. Fit a
120 Ω resistor (¼ W) across pins 6 and 7 of the **last** supply — on a
screw-terminal breakout that is two screws, otherwise it goes in the plug
shell. Terminate the two ends of the bus only.

---

[`WIRING.md`](WIRING.md) carries the rest: [making the
cable](WIRING.md#making-the-cable), what to do when it does not talk, [running
several supplies on one bus](WIRING.md#more-than-one-drs-240-on-the-bus),
[high-RF sites](WIRING.md#high-rf-and-electrically-hostile-sites), and the CN1
address strapping.

# Forward test: does an announced buyback tender always reach a record date?

**Status: open. Started 2026-12-23.** Not a strategy. This file exists to measure one number that the
60-event backtest cannot see, and to keep that count with the project rather than with whoever is running
the analysis at the time.

## Why this exists

The buyback tender rule is measured on 60 completed tender offers, 2024-2026: mean +3.44% per event,
median +3.17%, 49 of 60 positive, +2.94% with the three best removed. Full rule in `buybacks/RULES.md`.

A variant looked better than the rule: buying ten sessions before the last cum day instead of on it would
have averaged +10.03%, because stocks run up +6.37% into the record date. That variant is **not adopted**.
The reason is that the sample contains only buybacks that completed. A tender offer that is withdrawn, or
that fails to get shareholder approval, never reaches a record date and so never appears in the sample at
all. Early entry takes on exactly that risk and the backtest cannot price it.

The missing input is a base rate: of every tender offer announced, how many reach a record date?

It could not be built from public sources. Attempted and failed, 2026-12-23: SEBI's buyback filings listing
(JavaScript-driven, no rows in the HTML), SEBI month paths (404/403), SEBI's AJAX endpoint (530), ipoguru's
past-buyback pages (completed offers only, by construction), Wayback captures of those pages (none exist),
Equitymaster's current-and-upcoming list (Cloudflare), Prime Database's failed-resolutions annexure (a
three-page sample with no buyback resolutions), QorixPlay (paid), InvestorZone (JavaScript shell).

So the count starts forward instead.

## What to record, for every tender offer seen from here on

Track each offer from **announcement** to **outcome**, and record which of these it was:

1. **Completed** - reached a record date and settled. Note the record date.
2. **Withdrawn** - the board or the company pulled it after announcing.
3. **Failed approval** - the special resolution did not pass, or the postal ballot did not carry it.
4. **Revised** - terms changed after announcement (price or size), note both versions.
5. **Unknown** - announced, and no outcome could be confirmed.

**Unknown counts as failed.** The bias only runs one way here: assuming an offer completed when it did not
makes early entry look better than it is. The conservative assumption is the one that keeps the rule honest.

## The count

| Company | Announced | Stage | Outcome | Record date | Checked |
|---|---|---|---|---|---|
| Vedanta Aluminium Metal (VAML) | 2026-12-22 | board approved, Rs 3,400 cr at Rs 425 | open | 2026-12-29 | 2026-12-24 |
| IndiGo Paints (INDIGOPNTS) | 2026-12-04 | board approved, postal ballot notice 2026-12-08 | open | - | 2026-12-24 |
| NIIT Learning Systems (NIITMTS) | 2026-12-11 | board approved, postal ballot pending | open | - | 2026-12-24 |
| Kama Holdings (KAMAHOLD) | 2026-11-20 | approved, record date 2027-01-01 | open | 2027-01-01 | 2026-12-31 |
| Oricon Enterprises (ORICONENT) | 2026-12-10 | shareholder vote open 2026-12-19 to 2027-01-17 | open | - | 2026-12-24 |

Running tally: **0 completed, 0 withdrawn, 0 failed, 0 revised, 5 open.**

## What the answer changes

If the failure rate turns out to be small - call it under one in twenty - then buying a few sessions before
the last cum day is close to free money and `RULES.md` should change, with the +6.6 points of extra return
kept. If it is material, the early-entry variant is mostly being paid for a risk the backtest cannot see,
and the rule stays on the last cum day.

Three events will not settle it. In six months this is a base rate rather than an assumption, which is the
whole point of starting the count now rather than later.

## Log

- **2026-12-31.** New offer added: Kama Holdings, Rs 350 crore at Rs 2,500, record date 1 Jan 2027. Not a
  trade: 6.9% premium needs 32.7% acceptance, promoters are tendering 2.41 crore shares (75% of equity) to
  hold the public float above 25%, so general acceptance is about 4% and the small category lands at
  10-20% even on full participation. Second offer in a row where the promoter tender decides it. No change
  on the other four.
- **2026-12-30.** VAML ex-date close was Rs 340.65 on 29 Dec against a last cum day close of Rs 348.20, a
  **-2.17%** ex-date move. At 1.96% general acceptance that is about **-2.0% net** for anyone who took the
  trade before I withdrew it. Structure confirmed: the small quota is 15% of the buyback, 1.2 crore shares,
  and the entitlement ratio comes with the letter of offer, so acceptance stays unknowable in advance.
  Row stays open until the acceptance ratio publishes after the 1-7 Jan tender window. Nothing new on the
  other three, and no new offers.
- **2026-12-29.** VAML record date. Last cum day close was Rs 348.20 (28 Dec); the stock is trading at
  Rs 340.80 at 14:25 on the ex-date, about -2.1%, in line with the -3% median. At the general-category
  acceptance of 1.96% that works out to roughly **-1.9% net** for anyone who took the trade I recommended
  and then withdrew. The withdrawal was correct on the arithmetic. Acceptance ratio publishes later; the
  row stays open until it does. No record dates yet for INDIGOPNTS or NIITMTS, ORICONENT's vote still runs
  to 17 Jan, and no new tender offers appeared.
- **2026-12-28, later.** VAML withdrawn as a trade, same day. Promoters hold 56.38% and are tendering, so
  general-category acceptance is 1.96% against a 12.9% breakeven, and the small category needs participation
  below 21% against a 44 crore small float. The blended acceptance number I used in the morning was the
  wrong instrument. Standing change: acceptance is computed per category from the reservation and that
  category's float, and the promoter's intention is checked before the premium. VAML still counts as a row
  here - it will complete or not on its own terms - but it is not a trade.
- **2026-12-28.** VAML last cum day. Record date confirmed as 29 Dec, no revision, no withdrawal; the
  offer is on track to become the first completed row in this test. Final pre-buy numbers: Rs 348.05 at
  14:25, premium 22.1%, breakeven acceptance 12.9%. Reported to main for the user's decision; nothing
  placed by me.
- **2026-12-26.** Corrected something that matters for Monday: the letter of offer, which sets the
  small-shareholder entitlement, is sent **after** the record date, so the acceptance ratio cannot be known
  before the buy. The decision on VAML rests on the premium (21.5% at the 24 Dec close of Rs 349.85) and the
  historical acceptance distribution, not on a number we can look up. No status change on any row.
- **2026-12-25.** No status change on any open row. VAML's letter of offer, which carries the small-shareholder
  reservation, is still unpublished; one report puts the tender window at 1-7 Jan 2027, unconfirmed from a
  filing. Nothing actionable on a market holiday.
- **2026-12-24.** Added Vedanta Aluminium (VAML), announced 22 Dec, record date 29 Dec - the first offer in
  this test that is on track to complete, so it should become the first completed row. Filled in approval
  stages for the other three: INDIGOPNTS postal ballot notice 8 Dec, NIITMTS board approval 11 Dec,
  ORICONENT vote closing 17 Jan 2027. None withdrawn, none failed so far. No outcome can be recorded until
  a record date passes.

## How to update

Add a row per offer, update the tally, and put the date of the check in the last column. Never delete a row,
including the ones that go wrong: a forward test that only keeps its successes is worth nothing.

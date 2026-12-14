# Business brief: SuryaSaathi, an AI sales agent for home rooftop solar in Odisha

> Independent prototype. Modelled on the kind of residential rooftop programme Tata Power runs as Solaroof
> (which launched an Odisha campaign in Bhubaneswar in June 2025). Not affiliated with Tata Power or any
> installer. No logos. **All prices are invented demo data.** Subsidy figures are the published ones, stored with an `as_of` date.

## 1. The business and what it sells

A rooftop solar installer sells on-grid home systems (1, 2, 3 and 5 kW in this demo) plus installation,
net-meter paperwork and help with the government subsidy. Two subsidies stack in Odisha:

| System size | Central (PM Surya Ghar) | Odisha top-up | Total |
|---|---|---|---|
| 1 kW | ₹30,000 | ₹25,000 | ₹55,000 |
| 2 kW | ₹60,000 | ₹50,000 | ₹1,10,000 |
| 3 kW and above | ₹78,000 | ₹60,000 | ₹1,38,000 |

Source: SolarSquare Odisha guide (updated Nov 2026); the same state top-up appears in Tata Power's release.
Some sites wrongly say there is no state top-up, so every figure carries `as_of` and the agent tells customers to confirm with OREDA.

Why this business suits an AI agent: the purchase is large (₹75,000–₹3,20,000 before subsidy), slow
(weeks), full of objections and paperwork questions, and **most leads die from silence, not from a "no"**.

## 2. Who buys (segments)

| Segment | Wants | Typical worry | What the agent does differently |
|---|---|---|---|
| Homeowner with a high bill (300+ units) | Lower bill | Payback, upfront cost | Leads with net cost after subsidy and payback years |
| Retired or cautious buyer | Certainty | Paperwork, after-sales service | Explains portal steps and honest timelines; offers a human |
| Comparison shopper | Best value | Cheaper local quote | Like-for-like comparison: panel, inverter, warranty, portal registration |
| Low-consumption household (<150 units) | Affordability | "Is it worth it?" | Smallest size, honest payback, no pressure; follow-up later |

Every lead also has a hidden segment: **who else decides** (spouse, son working in another city). The agent records it,
because "let me ask my wife" is not a no, and it changes when to follow up.

## 3. The sales journey today, and where it leaks

```
enquiry -> qualification -> estimate -> SITE SURVEY BOOKED -> quote -> deposit -> installation -> net meter -> subsidy
           (phone tag)       (manual)    ^ our conversion
```

Leaks in the manual process: slow first reply (hours, often next day); qualification depends on which salesperson picks up;
undecided leads are forgotten after one call; surveys get booked for people with no roof rights or 80 sq ft of roof,
wasting an engineer's visit.

## 4. What counts as a conversion

**A confirmed site-survey slot** for a qualified household (owns the roof or has rights to it, Odisha pincode, enough roof
area) with name and phone captured.

Why not the sale itself: nobody should sign for a ₹2 lakh system from a chat, and an honest firm quote is impossible
without an engineer checking roof area, shade, structure and wiring. The survey is the last step a chat agent can
complete honestly, and it is the step the sales team's capacity is planned around. The funnel is still tracked
before it (qualified, estimate shared) so drop-off is visible.

## 5. Objections and how the agent answers them

| Objection | Answer (facts come from tools, never from the model's memory) |
|---|---|
| Too expensive | Net cost after subsidy; subsidy arrives after installation so the upfront amount is the full price; loan/EMI via an advisor |
| A local installer is cheaper | Compare like for like: panel brand, inverter, warranty, service, subsidy-portal registration; never badmouth |
| Cloudy monsoon | Estimates already use a yearly average (~100 units/kW/month), not a sunny-day figure |
| Subsidy is a hassle | Portal steps and honest timelines from the knowledge base; an advisor helps with paperwork |
| Give me a discount | Only approved offers from the database; anything else becomes a human handoff, created in code |
| Let me think | Ask what exactly is undecided, answer it, agree a follow-up time |

## 6. Where AI creates measurable value (targets to test, not results)

| Lever | Today | Target | How it is measured |
|---|---|---|---|
| Speed to first reply | Hours | < 10 s p95 | `traces.latency_ms` |
| Consistent qualification | Varies by person | Same facts collected for every lead | Qualification accuracy vs labelled set (≥ 85%) |
| No forgotten leads | One call, then silence | Every undecided lead followed up on day 1, 3, 7 | `followups` table, sent vs due |
| Engineer time | Wasted on unqualified visits | Surveys only for qualified leads | Share of bookings with complete facts |
| Accuracy | Salesperson memory | 0 unsupported rupee figures reach customers | Money firewall + eval suite |

## 7. Who pays, and which number it moves

The installer's sales head pays for it. The number it moves is **surveys booked per 100 enquiries**, and with it the
cost per booked survey (today mostly salesperson time on unqualified or forgotten leads).

## 8. Guard rails (what the agent must never do)

Never invent or compute a price, subsidy or saving; never promise subsidy approval, a zero bill or exact savings;
never claim a booking the calendar did not confirm; never offer a discount; never ask for OTPs or bank details;
never message someone who said stop, or outside 9 am–8 pm IST; always say it is an AI.

## 9. When a human takes over

Discount or price-match requests (decided in code, not by the model), complaints, renters and apartments, anything
the tools cannot answer, a customer asking for a person, a calendar failure during booking, the model being down, and
the tool loop limit. The dashboard shows the queue with a summary; "Take over" mutes the bot for that lead.

## 10. Pitch

> Every solar enquiry gets an accurate answer in seconds, and no interested family is forgotten.

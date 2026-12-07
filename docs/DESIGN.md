# The web app's design language

The web app uses the owner's own design language, *designtheory*: its first direction, as the owner chose it. The values live in one place, the custom properties at the top of [web/app/globals.css](../web/app/globals.css). This page says how ClaimLens applies them. The decisions behind it are D314 to D316, D318 to D323 for the pages and charts, and D333 to D336 for the climate switch, the wallpaper and the rubric.

## Two climates

The app follows the visitor's light or dark setting (`prefers-color-scheme`) until the visitor picks a climate with the switch in the header. A cookie keeps the choice, and the server draws every later page in it. Picking the system's own climate clears the cookie, so the page follows the system again (D334).

- **Nocturne, by night:** a slate ground. Cards sit on a darker dial.
- **Daylight, by day:** a warm paper ground with lighter paper cards, in a dark lacquer case. The case is the header.

Every colour is an OKLCH value from the language's palette. Each token is a `light-dark()` pair, with Daylight's value first.

## The wallpaper

The owner's damask from the designtheory wallpaper study lines the ground and the case: tone on tone at the quiet step, at half the tile's drawn size, with gold dust in the case and no moulding at the seam. Cards, records and signals keep their own surfaces, so it never shows on them. It switches off in forced colours, when the system asks for more contrast, and in print (D335).

## The rules ClaimLens keeps

- **Light marks state only.** The four signals are alert, caution, live and done. Each shows as a glyph in its colour beside a word set in ink. The word carries the meaning, so the glyph is hidden from screen readers. Apart from gold and the rubric, nothing else on the page is coloured: a span's kind in a trace is a category, not a state, so its label carries no colour. The phases on How it's built are states, so a done phase carries the done signal's rule and the phase in progress the live signal's.
- **The rubric marks the way through a page.** It is a Tyrian purple, lighter by night. It sets the line above each page's title, the numbers of steps, the decisions cited on How it's built, link underlines and the current section in the header. It is never a state, never a fill and never body text (D336).
- **Gold marks the record in focus only.** Here that is an answer: a gilt seam runs under its title, and a seal in gold leaf sits beside it. A refusal, an error or a question back from the agent is not a record, so it gets a plain line instead, and no seal. The brand's mark is the one other gold on the page.
- **A signal follows its local ground.** The case is dark in both climates, so inside it the signals, gold and the rubric always take their night values.
- **The one commit action on a screen is a block of ink.** That is Ask, or Send reply when the agent asks for a detail, or the hosted login. Every other button is a hairline, including the three roles on the local login page.
- **Success is a check and a word.** The check is lit blue-green (mint at night) for four seconds, then settles to ink. The word stays.
- **Green is not a signal colour.**

## Pages

- **Overview (`/`, public).** What ClaimLens is, then six figures, the same question asked as each role, how a question flows, accuracy against cost and the red team. The policy server's step in the flow is set in the case's lacquer: it is the hop the design is about.
- **Ask (`/ask`, login).** The question box with three example questions for the role, the answer as the record in focus, and a side panel for the answer: role, model, time, cost, tokens, steps and a small timeline, from the question's own trace. The full trace opens in a new tab, so the answer stays (D332).
- **Evaluation (`/evaluation`, public).** The development and held-out sets, as two links that read as one control. Each set has the scatter, what the benchmark asks, every setup with its interval, the red team and the CI gate.
- **Trace (`/traces/{id}`, login).** Where the time went, as a timeline, then every span's attributes.
- **How it's built (`/how-its-built`, public).** Four figures, then the idea, the architecture, a question's path, the defense in depth, how accuracy was measured, the key decisions, how it was built, and why this stack: each choice, the usual alternatives and why this one fits, with the decisions behind it (D333, D337). On a wide screen a contents list stays beside the sections. Its prose is `web/lib/build-story.json`, which a test holds to the decision log and the code (D324, D325).

Every figure on the public pages comes from `web/lib/results-summary.json`, which `scripts/web_summary.py` writes from `results/` (D319). None is typed into a page.

## Charts

- **Thin marks in the inks, with a recessive grid.** Colour is kept for state: caution for an over-refusal, alert for an attack that got through.
- **Shape tells the system, and a label tells the model.** The setup the app runs is filled and ringed. Whiskers are 95% intervals.
- **Every length is an SVG attribute,** never a style attribute. A bar is an SVG stretched to its cell (D320).
- **A mark's tooltip is its own `<title>`.** The evaluation table holds every number the scatter draws.
- **On a phone,** the scatter's marks carry no labels: the legend and the ring say which is which. Its axis text grows to stay readable.
- **An answer's chart** appears only when its table reads as one bar chart (D321).

## Diagrams

- **Boxes and lanes on the dial, in thin rules.** What holds even if the model is jailbroken, the policy server and the database, sits in the case's lacquer, as the overview's key hop does. By night the case is close to the ground, so the sequence's band lifts toward the ink instead.
- **Every position is an SVG attribute,** and each box and step is its own `<title>` (D326).
- **A narrow screen gets the tall architecture,** and the numbered steps in place of the sequence. The hint to hover shows only where a pointer can hover.

## Faces

| Face | What it sets |
|---|---|
| Cinzel | The app's name, page titles, and the title of the record in focus |
| IBM Plex Sans | All civic text: questions, answers, labels and notes |
| JetBrains Mono | Identifiers, SQL, role names, request ids, the character count, timings, and chart text |

**Long titles.** Cinzel sets a title of up to 32 characters, and only in the scripts it has. A longer question gets the short title "Your question" in Cinzel, with the question itself below it in the civic face.

**Faces never mix within a title.**

**Where the fonts come from.** They are bundled with the app from pinned `@fontsource` packages, under the SIL Open Font License, so the site serves them itself. The content security policy's `default-src 'self'` covers them, and no font host is contacted.

## Status, signal and edge

| Status | Signal | Edge of the card |
|---|---|---|
| Answered | done, lit, then ink | none; the gilt seam under the title |
| The agent needs a detail | caution | 2px, caution |
| Declined | caution | 2px, caution |
| Blocked | alert | 4px, alert |
| Not answered | alert | 4px, alert |

An error from the web app itself shows as the alert state, and a login notice as the caution state.

## What the design must not break

- **No inline styles,** since the content security policy forbids them. Every style is in a stylesheet.
- **No `<svg>` of the record's own in the result or trace views.** The test for injected markup forbids it there. So the glyphs and the seal are CSS masks over empty spans, drawn from shapes in `web/app/components/signals/` and `web/app/components/seal/`. The answer's chart is a slot that the ask form fills, and it has its own injection test (D321).
- **The test ids the tests use:** `status`, `answer`, `result-table`, `result-chart`, `metric`, `sql-N`, `role`, `spans` and `login-ROLE`. The names the end-to-end tests click must also stay: Ask, Send reply, Trace, Open the full trace, Log out, Skip to content, the climate switch's Switch to dark and Switch to light, and the sections' Evaluation and How it's built links.
- **Forced colours** (Windows high contrast): glyphs, the gilt seam and the state edges fall back to the system's text colour, and the wallpaper is off.

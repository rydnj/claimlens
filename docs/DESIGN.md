# The web app's design language

The web app uses the owner's own design language, *designtheory*: its first direction, as the owner chose it. The values live in one place, the custom properties at the top of [web/app/globals.css](../web/app/globals.css). This page says how ClaimLens applies them. The decisions behind it are D314 to D316.

## Two climates

The app follows the visitor's light or dark setting (`prefers-color-scheme`).

- **Nocturne, by night:** a slate ground. Cards sit on a darker dial.
- **Daylight, by day:** a warm paper ground with lighter paper cards, in a dark lacquer case. The case is the header.

Every colour is an OKLCH value from the language's palette.

## The rules ClaimLens keeps

- **Light marks state only.** The four signals are alert, caution, live and done. Each shows as a glyph in its colour beside a word set in ink. The word carries the meaning, so the glyph is hidden from screen readers. Nothing else on the page is coloured: a span's kind in a trace is a category, not a state, so its label carries no colour.
- **Gold marks the record in focus only.** Here that is an answer: a gilt seam runs under its title. A refusal, an error or a question back from the agent is not a record, so it gets a plain line instead.
- **A signal follows its local ground.** By day, anything inside the dark case takes the night values.
- **The one commit action on a screen is a block of ink.** That is Ask, or Send reply when the agent asks for a detail, or the hosted login. Every other button is a hairline, including the three roles on the local login page.
- **Success is a check and a word.** The check is lit blue-green (mint at night) for four seconds, then settles to ink. The word stays.
- **Green is not a signal colour.**

## Faces

| Face | What it sets |
|---|---|
| Cinzel | The app's name, page titles, and the title of the record in focus |
| IBM Plex Sans | All civic text: questions, answers, labels and notes |
| JetBrains Mono | Identifiers, SQL, role names, request ids, the character count, and timings |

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
- **No `<svg>` in the result or trace views.** The test for injected markup forbids it there. So the glyphs are CSS masks over empty spans, drawn from the language's 16-pixel signal shapes in `web/app/components/signals/`.
- **The test ids the tests use:** `status`, `answer`, `result-table`, `metric`, `sql-N`, `role`, `spans` and `login-ROLE`. The names the end-to-end tests click must also stay: Ask, Send reply, Trace and Log out.
- **Forced colours** (Windows high contrast): glyphs, the gilt seam and the state edges fall back to the system's text colour.

# M City holiday themes

Date-switched holiday decorations for M's City, added Dec 23, 2026. This folder holds the holiday layer and the small hook that loads it. The full M City page is not included here.

## Files

| File | What it does |
|---|---|
| `vendor/holiday/mcity_holiday.js` | Reads the schedule, picks today's theme, and adds one decoration layer inside the City |
| `vendor/holiday/mcity_holiday.css` | Decoration styles, active only when the City has the Christmas or New Year's class |
| `vendor/holiday/mcity_holiday_dates.txt` | Date schedule, same line format and dates as the Blackboard `idle_theme_dates.txt` |
| `examples/index-hook.html` | The 4 lines added to the City page just before `</body>` |

## How it works

- The browser loads `vendor/holiday/mcity_holiday_dates.txt` and uses today's date in America/New_York. The first inclusive range that contains today wins.
- Dec 23 to Dec 26: Christmas, with falling snow, a string of lights along the top, a small tree, and a red and green border.
- Dec 27 to Jan 2: New Year's, with fireworks, gold accents, a gold City title, and a "Happy New Year!" badge.
- A day in no range, a missing or unreadable schedule, or any error adds nothing, so the City looks as it did before.
- The decoration layer has `pointer-events: none`, so clicks, drags, zoom, and building panels work as before.
- Changing the dates later is an edit to the schedule file and a page reload.

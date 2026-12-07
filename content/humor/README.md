# Humor pool

Lines the receipt generator picks from at random. The humor is the main selling point, so this folder matters most.

## Rules

- Mostly English with Tagalog connector words, or full Taglish where it is funnier. Keep it short: one line must fit a 576 px (80 mm) receipt line.
- Light and friendly. No insults about looks, religion, politics or real people, and no brand names.
- Bikol lines can be added by the owner. Put them in their own file (`bikol.txt`) so they can be reviewed separately.
- One line per entry. Lines starting with `#` are comments.

## Tags and auto-fill

- A line can start with tags in brackets, e.g. `[duo gabi] text`. It then shows only when all its tags match. Tags: `solo duo trio group`, `umaga tanghali hapon gabi`, `weekend weekday` (one per group).
- Closing and hula lines can use `{people} {araw} {oras} {percent} {years}`.
- `hula.txt` holds the reminders (the file keeps its old name); the printer adds the word REMINDER.
- Every built-in closing and reminder has a people tag: `[solo]` for one person, `[many]` (or `[duo] [trio] [group]`) for two or more. Your own untagged lines fit any group size.
- Buyers can add their own lines from the admin page (`ui/admin.html`); those are stored in `data/humor_custom.json`, not in this folder.

## Notes for the generator

- A leading `1x ` in an item name is ignored (the generator picks the quantity).
- Long lines wrap on the receipt, so length is not a hard limit, but short lines look better on 58 mm paper.

## Files

| File | Use |
|---|---|
| `items.txt` | Fake receipt items, format `name\|price` (price `0` = free, prints ₱0.00) |
| `closing.txt` | Last line under the total |
| `hula.txt` | Reminder (paalala) printed above the closing line |
| `store_names.txt` | Random store names for the header |
| `themes/<theme>.txt` | Extra lines per occasion: birthday, kasal, debut, barkada, graduation. Lines with `\|` are items, lines without are closing lines |

All lines in these files are starter drafts. Review the tone and replace anything that does not sound right.

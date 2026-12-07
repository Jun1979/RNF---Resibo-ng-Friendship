# RNF: Resibo ng Friendship

A receipt photobooth. The customer takes a photo, and a thermal printer prints it with a randomized, sari-sari-store-style receipt in Taglish humor.

Status: early planning. No working code yet. See [PROJECT.md](PROJECT.md) for goals, decisions and next steps.

## Layout

```
PROJECT.md           goals, decisions, open questions, next steps
THIRD_PARTY.md       upstream code and its license notices
app/                 backend (webcam, printer, humor generator)
ui/                  offline HTML touch UI
content/humor/       humor lines by theme
docs/                parts list, bench-test steps, build flow
```

## Working on it

```
git clone https://github.com/Jun1979/RNF---Resibo-ng-Friendship.git
cd RNF---Resibo-ng-Friendship
```

Read `PROJECT.md` first. Keep it updated when a decision changes.

## Do not commit

- Customer photos or any test photo of another person.
- Secrets: admin PIN, keys, tokens.

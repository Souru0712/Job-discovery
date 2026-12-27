# Importing jobs from a CSV file

For jobs you collected by hand. Nothing in the file is opened or fetched; links are only stored.

## First time

```powershell
.venv\Scripts\engine source add csv:manual
```

```powershell
.venv\Scripts\engine source assess csv:manual
```

```powershell
.venv\Scripts\engine source enable csv:manual
```

`assess` asks where the data comes from and whether you may collect and keep it. The answers are your own conclusion, so the command works only in a terminal and asks you to type the source key at the end. A script cannot answer it.

Use one source per origin, for example `csv:manual` and `csv:recruiters`. Two sources are never confused with each other, and each has its own permission.

## Import

```powershell
.venv\Scripts\engine import csv jobs.csv
```

Another source: add `--source csv:recruiters`. A file to try the format with: [jobs.sample.csv](examples/jobs.sample.csv). Its three jobs are invented, so import it into a test database only.

## Format

UTF-8 with commas. In Excel, save as **CSV UTF-8 (Comma delimited)**. The first line holds the column names, in any order. `title`, `company` and one of `url` and `external_id` must be there; the rest can be left out.

| Column | Content | Limit |
|---|---|---|
| `title` | Required | 500 characters |
| `company` | Required | 300 |
| `url` | Link to the advert. Required when `external_id` is empty | 2,000, http or https, no login in it |
| `external_id` | Your own identifier, if there is no link | 300 |
| `requisition_id` | The employer's number | 200 |
| `locations` | Several are separated by `;`, for example `Austin, Texas, US; Remote` | 50 entries |
| `employment_type` | `full_time`, `part_time`, `contract`, `temporary`, `internship` | |
| `workplace_type` | `remote`, `hybrid`, `onsite` | |
| `salary_min`, `salary_max` | Plain numbers: `85000` or `42.50`. No thousands separator, because `1,200` and `1.200` differ between countries | |
| `salary_currency`, `salary_interval` | Required with a salary: `USD`; `year`, `month`, `week`, `day`, `hour` | |
| `posted_at` | `2026-01-31` | |
| `description` | Any text, also with line breaks inside quotes | |

An empty cell means that the advert does not say.

## What happens to your rows

| Case | Result |
|---|---|
| Same file again | Nothing changes |
| Known advert with different content | A new entry in its history; the old one stays |
| Known advert with the same content | Its last-seen time moves forward |
| Advert missing from a later file | Nothing. A CSV file is not a complete list, so absence closes no job |
| Row with a mistake | Rejected with every reason; the other rows are imported |
| Same advert twice in one file | The first row counts, the second is rejected |
| File that cannot be split reliably (wrong encoding, unknown column, missing quote) | Refused as a whole; nothing is imported |

An advert is recognized by `external_id` or, without one, by its link. `http` and `https`, a trailing `/`, and tracking parameters such as `utm_source` make no difference. If you later add an `external_id` to an advert that had none, it counts as a new advert.

The command names rejected rows as `record 2`: the second row after the header, not counting blank lines. Correct the file and import it again. Correct rows are recognized, so nothing is duplicated.

The complete original content of every row, rejected ones included, is kept in Bronze.

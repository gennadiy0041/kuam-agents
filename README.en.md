# 16 AI agents for a university

The agents check documents, deadlines and data, show the reason for every finding and prepare drafts. A member of staff makes the decision.

**[Live demo](https://gennadiy0041.github.io/kuam-agents/demo/)** · **[Slides](https://gennadiy0041.github.io/kuam-agents/)** · [Русская версия](README.md)

This is an independent project by a student of Abai Myrzakhmetov Kokshetau University. It is not an official university service. All data in the demo is invented. The interface is in Russian, with some texts in Kazakh.

| № | Agent | What it does |
|---|---|---|
| 1 | [Programme pre-check](agents/program_precheck) | Finds mismatches between the programme, the curriculum and the syllabi |
| 2 | [Licence margin](agents/license_margin) | Compares the share of teachers with a degree in each field with the licensing requirements and shows how many more are needed and by what date |
| 3 | [Book coverage](agents/book_coverage) | Compares syllabus reading lists with the library and prepares a purchase list |
| 4 | [Assignment control](agents/assignment_control) | Turns meeting minutes into a list of tasks with deadlines |
| 5 | [Student voice](agents/student_voice) | Groups survey comments in two languages by topic |
| 6 | [Enrolment navigator](agents/enrollment_navigator) | Shows which step of an application is still open |
| 7 | [Research profile](agents/science_profile) | Combines publication lists exported from research databases and prepares affiliation corrections |
| 8 | [Site watchdog](agents/site_watchdog) | Checks that university sites open and warns before a certificate expires |
| 9 | [Credit transfer](agents/credit_transfer) | Compares a transcript with the curriculum and drafts a decision |
| 10 | [Answers by the rules](agents/rules_answers) | Finds the answer in university rules and shows the quote |
| 11 | [Accreditation file](agents/accreditation_file) | Shows the evidence for each expert recommendation and what is missing |
| 12 | [Contract check](agents/contract_check) | Finds blank fields and mismatches in a draft contract |
| 13 | [Timetable check](agents/schedule_check) | Finds clashes in a timetable and suggests a free slot |
| 14 | [Test bank review](agents/test_bank) | Finds errors in test questions before the exam |
| 15 | [Order extracts](agents/order_extracts) | Checks an order and prepares a separate extract for each person |
| 16 | [Figures check](agents/figures_check) | Compares numbers in a report and on the website with the approved ones |

## How it works

1. An office exports a normal Excel, Word or PDF file. The agents do not need access to university systems.
2. The agent checks the file by rules. Limits are stored in a table that staff can edit.
3. Every finding shows its source (a file and a place in it, or a web address) and the evidence: a value, a quote or a calculation. In the panel, a member of staff can mark a wrong finding with one button.
4. The agent prepares a letter, a task or a report. A person edits, approves or rejects it, and the decision stays in the log.

In the panel the agents do not send or publish anything, and they do not score or rank people.

## Run

You need Python 3.10 or newer.

```
python -m pip install -r requirements.txt
python -m kuam_core demo      # all agents on invented data
python -m kuam_core serve     # web panel: http://127.0.0.1:8800
```

Tests:

```
python -m pip install -r requirements-dev.txt
python -m pytest
```

All 936 tests passed on 23 December 2026. 99 of them came with the older site watchdog.

## Language model

It is off by default, also in the live demo. Rules do the checks, so the same file gives the same result every time.

Seven agents can use a model as a helper: programme pre-check, licence margin, book coverage, assignment control, student voice, enrolment navigator and research profile. Before a text is sent, the core replaces the names, ID numbers, phone numbers and card numbers it finds with labels. It can miss a name, for example one without a patronymic. The answer must fit a JSON schema. For internal and personal data the shared core allows only a model on the university's own server.

The older site watchdog also has a command-line mode outside the panel. Its weekly review sends text from the website pages it has read to the Claude API, if you install the `anthropic` package and add a key. The switch, the masking and the server rule above do not apply to that mode.

## What is new and what is older

The shared core and 15 agents were written in December 2026. The ideas for several of them come from project documents I wrote in November 2026; there was no code for them. The site watchdog (agent 8) comes from a small tool I wrote in November 2026. One small function in the core, the call to the Claude API, is adapted from the same tool, and no agent in the panel uses it now.

I used AI coding tools to write the code.

## Before a pilot

- Some values in the `norms.csv` files are my suggestions, not official limits, and the university has to approve them. Their source is marked "Правило вуза" (university rule).
- A native speaker has to review the Kazakh texts.
- The agents have seen only invented files. Real exports may have other column names.

## Rights

The code is open to read. There is no licence yet, so all rights stay with the author.

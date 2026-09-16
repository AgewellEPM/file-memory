# App Store metadata draft

Ready to paste into App Store Connect. Confirm the final app name is available
and replace the URL placeholders before submission.

## Product fields

- Name: **List**
- Subtitle: **Your private memory for files**
- Primary category: **Productivity**
- Secondary category: **Utilities**
- Copyright: **© 2026 Agewell EPM. All rights reserved.**
- Privacy policy URL: publish `docs/app-store-privacy.html`, then paste its
  public HTTPS URL
- Support URL: public HTTPS page with a working contact route — still required
- Pricing: owner decision required

## Promotional text

Turn the folders you choose into a private, searchable memory—kept locally on
your Mac, with optional on-device AI.

## Description

List helps you find the files that matter and remember why they mattered.

Choose the folders List may access, and it builds a fast local catalog of file
names, paths, dates, tags, notes, and project context. Search later, inspect a
file’s history, browse topics and people, or revisit a day’s work from one
native menu bar app.

CORE FEATURES

• Search files and saved context from the menu bar  
• Add notes, tags, importance, origin, and project links  
• Browse daily summaries, topics, people, and related files  
• Preview, open, reveal, tag, and organize files you selected  
• Optional local AI through Ollama on your Mac  
• Optional activity journal with clear, separate consent

PRIVATE BY DESIGN

List has no account, advertising, analytics, telemetry, or cloud service. The
Mac App Store edition stores its catalog in a sandboxed container and accesses
only folders you choose through the macOS folder picker. Local AI connects
only to Ollama on this Mac. Activity journaling is off by default and never
records typed keys or pointer coordinates.

List works without Ollama. Core indexing, notes, browsing, and search remain
local and available without an AI model.

## Keywords

`files,search,memory,notes,tags,organize,productivity,local,privacy,ollama`

## Version 0.6.0 release notes

Initial Mac App Store release: private folder indexing, contextual file search,
daily memory views, local notes and tags, optional Ollama AI, and an opt-in
activity journal.

## Screenshot shot list

1. First-run folder consent, with Activity Journal visibly off.
2. Overview with real indexed-file counts and recent context.
3. Search results for a natural project/file query.
4. File detail showing notes, tags, origin, and related context.
5. Days view showing a local daily summary.

Use real app captures from a clean demo account. Avoid showing private file
names, developer paths, terminal windows, or features hidden in the Store
edition.

## Review notes

List is a menu bar file-memory app. On first launch, choose at least one folder
through the standard macOS folder picker; List indexes only selected folders.
Activity Journal is optional and off by default. If enabled, macOS may request
Accessibility and Input Monitoring for locally stored app/window context and
interaction types. Typed characters and pointer coordinates are never stored.
Screen capture is off by default. No account is required. AI is optional and
connects only to a local Ollama instance; indexing and search work without it.

## App Privacy answers

- Data collected: **No**
- Tracking: **No**
- Data linked to identity: **No**
- Accounts: none
- Third-party analytics or advertising SDKs: none

Revisit these answers before every release. Adding sync, cloud AI, telemetry,
or crash reporting changes the disclosure.

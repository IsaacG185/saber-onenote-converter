# Saber2OneNote

A desktop app that converts handwritten notes between
[Saber](https://github.com/saber-notes/saber) and OneNote, and keeps them the same. Handwriting stays
real ink that you can select, erase and recolour, not a picture.

![The Sync tab](docs/sync.png)

| Saber to OneNote | OneNote to Saber |
| --- | --- |
| ![The app lists the notes it found in Saber](docs/upload.png) | ![Choosing OneNote pages to save](docs/download.png) |

## Install

Download the file for your system from this repository's **Releases** page.

**Windows:** open `Saber2OneNote-Windows-Setup.exe`. It installs the app, adds it to the Start menu
and starts it. If Windows says it protected your PC, choose *More info*, then *Run anyway*. You don't
need administrator rights, and you can remove the app under *Settings > Apps*.

**Mac:** open `Saber2OneNote-macOS-AppleSilicon.dmg` (or `-Intel.dmg` on Macs with an Intel chip) and
drag the app onto *Applications*. The first time, open it once, then go to *System Settings > Privacy
& Security* and choose *Open Anyway*.

**Linux:** unpack `Saber2OneNote-Linux.tar.gz` and run `./Saber2OneNote`.

To update, download and install the new version the same way.

The warnings appear because the app isn't signed with a paid developer certificate.

## Use

**On Windows there is nothing to sign in to.** The app works with the OneNote program on your
computer, which is [free](https://www.onenote.com/download). The old *OneNote for Windows 10* app
doesn't work.

**Sync:** choose a notebook and click **Turn on sync**. New notes and changes then go both ways by
themselves, in the background.

- If you write on the same page in both, the writing from both is kept.
- If you delete a note or page in one, the app asks before deleting it in the other.
- Saber's folders become section groups and sections, inside a section group called *Saber*. Pages you
  add there become Saber notes.
- Changes made in OneNote are picked up while OneNote is open.
- Before a Saber note is changed, the old version is copied to `.saber2onenote/backups` in your home
  folder and kept for 30 days.
- Saber doesn't notice changes to a note that is open on the screen. Close and reopen the note to see
  them. If Saber saves over them, the app puts them back.

The other two tabs copy notes by hand.

**Saber to OneNote:** the app finds the notes of the Saber app by itself. Untick what you don't want,
choose a notebook and click **Send to OneNote**. The notes go into a section group called *Saber*.
**Preview** shows the result without changing anything.

**OneNote to Saber:** pick a notebook and click **Bring to Saber**. The notes appear in Saber by
themselves. Your OneNote notebooks are only read.

**Saber on a phone or tablet?** Export notes there as `.sba` files, copy them to your computer and
drop them on the app. If Saber isn't installed on the computer, notes from OneNote are saved as
`.sba` files that you can open with *Import note* in Saber.

You can stop and start again at any time: finished pages are skipped. Existing notes are never
changed or replaced; if one has changed since last time, you get a new copy. *More options* has the
settings for the notebook name, paper, and where notes are saved.

## What to expect

- **Kept:** pens, pressure, colours, highlighters, shapes, pictures, PDF backgrounds, and typed text
  with its formatting.
- **Saber to OneNote:** each Saber page becomes a OneNote page. Pencil loses its texture. Ruled paper
  is optional.
- **OneNote to Saber:** long pages are cut into several Saber pages. Text boxes move to the left
  margin, tables become plain lines, and attached files are only mentioned by name.
- **On Mac and Linux** the app signs in to Microsoft in your browser instead. Large notebooks take
  longer that way, some ink made on Windows can be missing, and a work or school account may need an
  administrator's approval.

The [command line guide](docs/COMMAND-LINE.md) has the full conversion tables.

## Privacy

Notes go directly between Saber and your own OneNote; there is no other server. The app keeps a list
of finished pages in the `.saber2onenote` folder in your home folder. On Mac and Linux it also keeps
your Microsoft sign-in there until you click **Sign out**.

## For developers

    pip install -e ".[app,test]"
    saber2onenote-app            # the app
    saber2onenote --help         # the command line
    pytest

[PUBLISHING.md](PUBLISHING.md) covers the Microsoft registration and making a release.

## Licence

[MIT](LICENSE). This is an independent project, not made or endorsed by Microsoft or the makers of
Saber. The downloads include Qt for Python (PySide6), used under the LGPL.

# Command line

On Windows with the OneNote program installed, leave out every sign-in option below: `upload` and
`download` use that program directly.

Everything the app does also works from a terminal. For the app itself, see the
[README](../README.md).

Converts handwritten notes between [Saber](https://github.com/saber-notes/saber) and OneNote, in
both directions. Handwriting stays real ink that you can select, erase and recolour, not a picture.

- Saber to OneNote: `preview` and `upload`
- OneNote to Saber: `download`

## Install

Needs Python 3.10 or newer. In the repository's folder:

    pip install .

If your system can't find the `saber2onenote` command afterwards, use `python -m saber2onenote`.

# Saber to OneNote

## 1. Get your notes out of Saber

Either export notes as `.sba` files from the app, or point the tool at Saber's own folder of `.sbn2`
files. If you copy `.sbn2` files by hand, copy the `.sbn2.0`, `.sbn2.1`, … files too: they hold the
images and PDFs. The `.sbe` files on a Nextcloud server are encrypted and can't be read.

## 2. Preview (no account needed)

    saber2onenote preview "My note.sba"
    saber2onenote preview path/to/Saber -o previews

This writes HTML files drawn from exactly what would be uploaded. Nothing leaves your computer.

## 3. Upload

<a id="sign-in"></a>Microsoft requires a sign-in. There are two ways.

**Quick, for trying it out: a temporary token**

1. Open <https://developer.microsoft.com/graph/graph-explorer> and sign in.
2. Click your profile picture, then *Consent to permissions*, and consent to `Notes.ReadWrite`.
3. Copy the token from the *Access token* tab.
4. Run the command below and paste the token when asked. It isn't shown or saved.

       saber2onenote upload "My note.sba" --paste-token --verify

Treat the token like a password. When it expires, get a new one and rerun the same command.

**For regular use: a code in your browser**

If your copy has a client ID built in, leave out `--paste-token`. The tool shows a code to enter in
your browser and remembers the sign-in in `~/.saber2onenote`; `saber2onenote logout` removes it.
Otherwise make an app registration as described in [PUBLISHING.md](../PUBLISHING.md) and add
`--client-id YOUR-ID`.

## Where things go

| Saber | OneNote |
| --- | --- |
| Whole library | Notebook "Saber" (`--notebook NAME`) |
| Folder | Section; `Maths/Algebra` becomes "Maths - Algebra" (`--section NAME` uses one section) |
| Each page of a note | Its own page: "Note (1)", "Note (2)"; blank pages are skipped |

Rerunning skips pages that are already uploaded. A page that changed is added as a new copy; the old
one is never edited or deleted. `--force` uploads everything again.

## What to expect

| Saber | In OneNote |
| --- | --- |
| Pens, shapes | Ink with the same position, colour and pressure |
| Highlighter | Highlighter ink; it stays readable over text |
| Pencil | Ink in a flat, lighter colour, without the texture |
| Typed text | Editable text in OneNote's font, so long lines can wrap differently |
| Images, SVGs, PDF pages | Pictures behind the ink; more than four on a page are merged into one |
| Ruled or squared paper | Left out unless you add `--paper always` |
| Coloured paper | A background picture; `--paper never` leaves it out |

Pages are scaled to A4 width. Very tall pages are shrunk to fit OneNote's ink coordinate range.
A page over Microsoft's 4 MB limit gets smaller pictures, then slightly simplified ink; if it is
still too big, it is reported as failed. Line widths follow Microsoft's published pressure curve,
but OneNote's own isn't documented. If widths look wrong, try `--no-pressure`.

# OneNote to Saber

Sign in as described under [Upload](#sign-in). `--paste-token` works here too.

    saber2onenote download --paste-token                                   (lists your notebooks)
    saber2onenote download --paste-token --notebook "Uni" --page "Week 1"  (one page)
    saber2onenote download --paste-token --notebook "Uni"                  (everything)

Notes are saved in `from-onenote/Notebook/Section/` (`-o` changes the folder). Your OneNote
notebooks are only read, never changed.

**Get them into Saber.** For a few notes, use *Import note* on Saber's home screen, which takes one
`.sba` file at a time. For many, add `--loose` and copy the resulting folders into Saber's own notes
folder while Saber is closed. Keep the `.sbn2.0`, `.sbn2.1`, … files next to their notes.

To see a result without opening Saber, run `saber2onenote preview` on the downloaded file.

| OneNote | In Saber |
| --- | --- |
| Pen | Fountain pen ink with the same position, colour and pressure |
| Highlighter | Highlighter, in the closest colour Saber can show |
| Typed text | Saber's one text layer: formatting, lists, to-dos and links are kept, but text boxes move to the left margin |
| Tables | Plain lines, with cells separated by a bar |
| Pictures, PDF printouts | Pictures; one that fills the page behind ink becomes the page background |
| Attached files, audio | Not converted; attached files are mentioned by name |
| Endless page | Cut into Saber pages, between lines of writing where possible |

- Each OneNote page becomes one note. `--join-numbered` joins "Name (1)", "Name (2)" … again, which
  is how `upload` names the pages of a long note.
- Rerunning skips pages that haven't changed. A changed page is saved as a new file next to the old
  one, so nothing you edited in Saber is overwritten.
- **Missing handwriting:** Microsoft's service doesn't return some ink made in OneNote for Windows.
  The tool tells you when a page has only such ink. In OneNote, select the ink, right-click, choose
  to treat it as a drawing, let it sync, and download again. Turning off *Enable automatic
  handwriting recognition* under File > Options > Advanced avoids this for new notes.
- OneNote limits how many requests you can make per hour. The tool waits when told to, so a big
  notebook can take a while.

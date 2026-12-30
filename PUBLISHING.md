# Publishing the app

The Windows version works with the OneNote program on the computer. It needs no Microsoft account,
registration or client ID, so you can release it right away.

## 1. Try it with a real account

On Windows with Python installed, double-click `start-windows.bat`. Elsewhere:

    pip install -e ".[app,test]"
    saber2onenote-app

Upload one note, look at it in OneNote, save it back, and open that file in Saber. The automatic
tests use a pretend OneNote server, so they can't replace this step.

## 2. Put it on GitHub

Create an empty repository on GitHub, then run this in the project's folder:

    git init -b main
    git add .
    git commit -m "First version"
    git remote add origin https://github.com/IsaacG185/saber2onenote.git
    git push -u origin main

The tests start by themselves; see the *Actions* tab.

## 3. Release

    git tag v1.0.0
    git push origin v1.0.0

GitHub builds the Windows installer, checks that it installs and starts, and puts it on the
*Releases* page. The build stops if the tag doesn't match the version in
`saber2onenote/__init__.py`. Raise that version for every later release.

Every push to `main` also builds the installers without a release, so that you can try them first.
They appear at the bottom of the finished run under *Actions* > *Release*.

## Optional: Mac and Linux

There the app has to go through Microsoft's online service, which only accepts registered apps. Until
you add a client ID, only the Windows installer is built. The registration is free but
needs a Microsoft directory, which an Azure account provides. The client ID isn't a secret.

The easiest way is to start the app on a Mac or Linux computer and click **Sign in with Microsoft**.
While no ID is built in, it walks you through the registration step by step. These are the settings it asks for:

| Setting | Value |
| --- | --- |
| Name | `Saber OneNote Converter`. People see it when they sign in, so avoid names that look like Microsoft's or Saber's own. |
| Account types | *Any Entra ID Tenant + Personal Microsoft accounts* |
| Redirect URI | *Public client/native (mobile & desktop)*, `http://localhost` |

Microsoft lists an Azure account with an active subscription as a requirement. Then copy the
*Application (client) ID* into `saber2onenote/config.py`, so that your users skip all this:

    CLIENT_ID = "00000000-0000-0000-0000-000000000000"

Only the command line's sign-in with a code also needs *Allow public client flows* turned on, under
*Authentication*.

Don't create a client secret. A desktop app can't keep one, and this one doesn't need it.

**Work and school accounts:** people see an "unverified" note when they sign in, and many
organisations block such apps until an administrator approves them. Microsoft's publisher
verification removes this, but only for apps registered with a work or school account.

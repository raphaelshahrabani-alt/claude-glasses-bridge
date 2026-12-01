# Running the glasses on a Windows PC

This moves the glasses assistant from your MacBook to a PC that stays on, so it works whenever you
call, and (with Tailscale) from anywhere, not just on your home Wi-Fi.

> **Setting it up for the first time, without a Mac setup to move?** [START-HERE.md](START-HERE.md) is the short
> version. This guide has every detail, and the "If something goes wrong" section at the end.

## What moves, and what stays on the Mac

| Moves to the PC | Stays on the Mac |
| - | - |
| Claude Code (logged in to your Claude account) | Xcode, for installing the phone app |
| The voice program and VisionClaw's login service | |
| Your profile, email accounts and keys (you enter them again) | |
| Chrome with the Claude extension | |
| Your project folders | |

The phone app was installed with a free Apple account, which expires every 7 days. About once a
week, plug in the iPhone and press ▶ in Xcode on the MacBook. That's the only time the Mac is needed.

## Part 1: Install on the PC

Open **PowerShell**: press the Windows key, type `PowerShell`, press Enter. Run each command by
pasting it and pressing Enter.

**1. Python and Git**

Use the websites; they're the most reliable. (`winget`, Windows' built-in installer, hangs on some PCs.)

- **Git:** go to **git-scm.com/download/win**, click **Click here to download**, open the file, click
  **Next** on every screen, then **Install** and **Finish**.
- **Python:** go to **python.org/downloads/release/python-31210/** (Python 3.12.10), scroll down to
  *Files*, and click **Windows installer (64-bit)**. Open it, and **tick "Add python.exe to PATH"** at
  the bottom of the first screen before you click **Install Now**.

  Don't use the big yellow button on python.org's front page: it now gives a newer "Python Install
  Manager", which can get stuck on "Getting the system ready for install...". If Python 3.12.10 has no
  Windows installer, use Python 3.13 the same way (python.org/downloads, find *Python 3.13.x*, take its
  *Windows installer (64-bit)*).

Then open a **new** PowerShell and check both: `py --version` and `git --version`.

**2. Claude Code**

```powershell
irm https://claude.ai/install.ps1 | iex
```

Close PowerShell, open a new one, type `claude`, press Enter, and log in with the same Claude
account you use on the Mac. When you see the prompt, type `/exit`.

**3. Download this software**

```powershell
cd $HOME
git clone https://github.com/raphaelshahrabani-alt/vision-claw claude-glasses-bridge
cd claude-glasses-bridge
```

The last word in the `git clone` line names the folder `claude-glasses-bridge`, which the rest of this guide uses.

**4. Run the setup**

```powershell
py glasses.py setup
```

It installs Node.js and Tailscale if they're missing (it tries `winget`, gives up after 10 minutes if
that hangs, and then names the website to use instead; Windows asks for permission; click Yes),
downloads VisionClaw, installs everything, and asks for your LiveKit details:

- On **cloud.livekit.io**, open your project, then **Settings → API Keys → Create key** (name it
  `pc`). Copy the **secret** right away; it's shown only once.
- The address is on the same Settings page and looks like `wss://your-project.livekit.cloud`.
- For the **access code**, press Enter to make a new one, or type one you choose. It's what you type
  into the phone app.

If it prints **Still to do**, do those things, then run `py glasses.py setup` again. It picks up where
it left off and skips what's done.

If you need a new access code (for example, because it showed up in a screenshot), run
`glasses newcode`, write down the new one, and restart with `glasses stop` then `glasses start`.

**5. Make `glasses` work from anywhere** (paste once, then open a new PowerShell window)

```powershell
$p = [Environment]::GetEnvironmentVariable('Path','User'); [Environment]::SetEnvironmentVariable('Path', "$p;$HOME\claude-glasses-bridge", 'User')
```

Then `glasses help` shows every command.

## Part 2: Your keys, email and profile

Create new ones here (the old ones on the Mac still work; each is separate):

```powershell
glasses key ELEVEN_API_KEY
glasses key DEEPGRAM_API_KEY
glasses email add you@gmail.com --name "Your Name"
glasses email add your-other-address@gmail.com --name "Your Name"
glasses email list
```

Each key is checked as you save it. For email, make a new Google **app password** for each account
(myaccount.google.com/apppasswords); the old ones can't be shown again. Paste each into the prompt;
nothing shows while you paste.

**Your profile.** This is how the glasses know who you are and which businesses to follow in the news.
Run:

```powershell
glasses profile
```

It asks short questions: your name, what you do, your time zone, then for each business its name, what
it does, its website and competitors or names to watch. Then news topics you care about, and any
software projects. Press Enter to skip any question. When you ask "what's new" or "catch me up", it
searches the web for each business, competitor and topic you listed. Run `glasses profile` again
whenever something changes: it offers to keep the profile, edit it in Notepad (E), or redo the
questions (R; the old one is saved as `persona.md.bak`). Restart afterwards with `glasses stop`, then
`glasses start`.

**Chrome control.** On the PC, open Chrome, install the **Claude** extension from the Chrome Web
Store, and sign in. Then in PowerShell: `claude`, type `/chrome`, choose **Enabled by default**, then
`/exit`. Chrome has to be open for the glasses to use it.

**Your projects.** Put them where Claude Code can see them, for example on the PC's Desktop. If a
project is on GitHub: `cd $HOME\Desktop` then `git clone <its address>`. Others you can copy over with
a USB stick or a cloud drive.

## Part 3: Let your phone reach the PC

Right now your phone finds the software through your home Wi-Fi. To reach it from anywhere, use
Tailscale: a free private network for your own devices. Nothing is opened to the public internet.

1. Open **Tailscale** from the Start menu and sign in (Google, Apple or Microsoft account).
2. In a browser, go to **login.tailscale.com/admin/dns** and check that **MagicDNS** is on, and click
   **Enable HTTPS** under HTTPS Certificates. (The phone app only talks to a secure address.)
3. In PowerShell:

   ```powershell
   glasses start
   glasses phone
   ```

   `glasses phone` shares the login service with your own devices and prints an address like
   `https://my-pc.tail1234.ts.net`. If it prints a link, open it and approve, then run it again.
4. On the **iPhone**: install **Tailscale** from the App Store, sign in with the same account, and
   leave it switched on.
5. In the **VisionClaw app**: set **Gateway URL** to the address from step 3 (it's on the login
   screen, or in Settings if you're already logged in), and log in with your access code.

## Part 4: Keep it always on

```powershell
glasses autostart on
```

That one command does three things:

- **Checks every 5 minutes** (while you're signed in to Windows) that the login service and the voice
  program are running, and starts whichever isn't. So it comes back after a sign-in, a restart or a
  crash. `glasses stop` keeps it stopped until Windows restarts or you run `glasses start` again.
- **Stops the PC sleeping** while it's plugged in (the screen can still turn off).
- Tells you about automatic sign-in, which you do yourself: after a restart the PC has to be signed in
  for it to run, because Claude Code uses your Windows login. Press **Windows + R**, type `netplwiz`,
  untick *Users must enter a user name and password*, click OK, and enter your password when asked.
  Do that only if the PC is somewhere private.

Also worth doing:

- Make Tailscale keep running: click the Tailscale icon near the clock, open its settings, and tick
  **Run unattended**.
- On a laptop, keep the lid from putting it to sleep: Control Panel → Power Options → *Choose what
  closing the lid does* → **Do nothing** when plugged in.
- Windows Update restarts the PC at night sometimes. With automatic sign-in on, everything comes back
  by itself within a few minutes.
- To undo it: `glasses autostart off`.
- On the **Mac**, quit Terminal (⌘Q → Terminate). If both are running, each call goes to one of them at random, which is confusing.

## Part 5: Make it know your businesses

The assistant is Claude Code itself, so it can do whatever Claude Code on this PC can do: use every connector on
your Claude account, every skill, agent and plugin installed on this PC, and every folder it's given. What it
doesn't have is anything that exists only on another machine (the Mac's `~/.claude` folder, projects that aren't
cloned here) or only in claude.ai (Projects, uploaded skills).

To keep up with every business it keeps **notes**, and reads them at the start of every call:

```powershell
glasses refresh
```

Claude Code looks into each business in your profile with everything this PC can reach (connectors, repos,
email, calendar, drive, hosting, databases, payments, social tools) and writes: `overview.md` (what matters
today), one note per business, and `capabilities.md` (what it could and couldn't reach, and exactly what to
connect to know more). It is strictly read-only: it can't write files itself (this program saves the notes) and
anything that would change something is refused. It takes several minutes and uses your Claude subscription (Opus).

- `glasses knowledge` lists the notes and shows the overview; `glasses knowledge acme` shows one.
- `glasses refresh schedule on` does it every morning at 06:40 while you're signed in (`off` stops it).
- You can say "refresh your notes" on a call; it runs the same command in the background.
- `glasses doctor` says how old the notes are.
- Read `capabilities.md` first. It is a to-do list: clone the repos it names into Documents, connect the
  connectors it says are missing (claude.ai → Settings → Connectors), and copy agents and skills from the Mac's
  `~/.claude` folder (`agents`, `skills`, `commands`) into `%USERPROFILE%\.claude`.

### Your Claude Code sessions, from this PC and the Mac

So the glasses know what you built, decided and left unfinished on both computers, they keep short summaries of your
Claude Code sessions (your questions and Claude's answers, no tool noise, with API keys, tokens and passwords blanked
out) and search them whenever you ask about earlier work ("where did we leave off on the invoice tracker?").

- **This PC's sessions** come in by themselves every half hour and on every `glasses refresh`, or now with `glasses sessions sync`.
- **The Mac's sessions**, every morning by themselves: install **Google Drive for desktop** (or OneDrive, iCloud,
  Dropbox) on both computers and make a folder in it, for example `claude-sessions`. On the **Mac**, in Terminal:

  ```bash
  ~/claude-glasses-bridge/bin/glasses-export-sessions "$HOME/Google Drive/My Drive/claude-sessions" --schedule
  ```

  Whenever the Mac is on (when it starts or wakes, and every half hour after that) it exports new sessions, plus your
  agents, skills, commands and `CLAUDE.md` (never settings or logins), into that folder. The Mac doesn't need to be on
  the rest of the time: work only happens on it while it's on, and that work reaches the PC within about half an hour.
  On the **PC**, point at the same folder once:

  ```powershell
  glasses sessions from "G:\My Drive\claude-sessions"
  ```

  (Use the folder's real path on the PC: open it in File Explorer and copy the address.) From then on the PC brings in
  what's new every half hour by itself (with `glasses autostart on`), and on every `glasses refresh`, and installs agents
  and skills that aren't on the PC yet without replacing any that are.
- **No synced folder?** Export once with `~/claude-glasses-bridge/bin/glasses-export-sessions` on the Mac, carry the zip
  over, and run `glasses sessions import $HOME\Downloads\claude-sessions-for-pc.zip`.
- `glasses sessions` lists everything it has, by project.

## Part 6: It looks after itself

You don't need a developer to fix the glasses. Talk to them:

- **"You keep mishearing Globex"**, **"your answers are too long"**, **"the camera is slow, fix yourself"**: it looks
  at its own logs and transcripts, finds what went wrong, and fixes it the smallest way that works. It learns the word,
  writes down how you like answers, changes a setting, or as a last resort changes its own code.
- **"Remember that I want business updates in two sentences"**: written in its lessons, read at the start of every call.
- **"Update yourself"**: it gets the newest version from GitHub.
- **"Undo that"**: it goes back to before its last change.

A change takes effect once you hang up: it restarts by itself within five minutes of no call going on.

**Right away, by itself** (with `glasses autostart on`, which you already have):

- **New versions:** every five minutes it checks GitHub, and as soon as there is a new version it gets it, tests it,
  and restarts once no call is going on. On your next call it says "I updated myself to the newest version: ...".
  No more `git pull`. (`glasses settings GLASSES_AUTO_UPDATE 0` turns this off.)
- **Learning from each call:** a few minutes after a call ends, it goes over that call in the background: what it
  misheard, where you corrected it, where you waited, the errors. It learns the names and how you like answers, and
  tunes its settings within safe ranges. On your next call it says what it learned. If something keeps going wrong in
  its code, it prepares a fix and asks you ("Say *apply the fix* if you want it"). A fix to its code is never applied
  without your yes. Each review uses a few minutes of Opus on your Claude subscription, at most one every 15 minutes.
  (`glasses settings GLASSES_REVIEW_AFTER_CALLS 0` turns this off.)

Neither ever runs during a call. `glasses improve schedule on` adds one more run at 03:20 every night, as a backup
for anything missed. What happened is in `glasses improve history` and in `%USERPROFILE%\.claude-glasses-bridge\self\auto.log`.

**How it stays safe:**

- Every change to its code must pass the program's tests first: nothing that worked may break.
- Changes stay on this PC. It never pushes to GitHub (that copy is public), and it never writes anything personal
  into its code. What it learns about you stays in `%USERPROFILE%\.claude-glasses-bridge`.
- If a change stops it from starting, it goes back to the version that worked, by itself, and tells you.
- It can't touch your keys, can't give itself new ways to send, post or spend, and can't change the parts that keep
  it safe.
- You can always look and go back:

| | |
| - | - |
| `glasses improve history` | everything it changed in itself, and when |
| `glasses improve report` | the last review of its calls: what it saw and did |
| `glasses improve apply` / `drop` | the prepared fix: apply it, or throw it away |
| `glasses improve undo` | back to before its last change to the code |
| `glasses improve` | go over the calls now, instead of waiting |
| `glasses update` | get the newest version now (tested first, kept only if nothing breaks) |
| `glasses settings` | its settings (keys hidden); `glasses settings NAME VALUE` changes one |
| `glasses restart` | restart the voice program now |

## Part 7: Check it

```powershell
glasses doctor
```

It checks the login service, the voice program, your keys, your email accounts, whether the phone can
reach the PC, and runs a short live test. Anything wrong gets a ✗ and the fix.

## Everyday commands

| | |
| - | - |
| `glasses start` | start everything (add folders to change where Claude works: `glasses start $HOME\Documents $HOME\Downloads`; the first one is where it works, the rest it may also read and change) |
| `glasses stop` | stop everything |
| `glasses status` | what's running |
| `glasses logs` | the end of the voice log (`glasses logs gateway` for the login service) |
| `glasses pick-voice` | hear the ElevenLabs voices and pick one |
| `glasses pick-voice free` | hear Deepgram's voices (paid from Deepgram's free credit, the same key as the hearing) and pick one, for example Jack, a lively British man, or Draco, a calm one. While one plays, `f` makes it faster and `s` slower. It then always speaks instead of ElevenLabs, which helps when ElevenLabs is out of credits. On a call, "talk faster" or "slow down" changes the speed too |
| `glasses livekit` | enter your LiveKit address, key and secret again (see below) |
| `glasses doctor` | check everything |
| `glasses live` | a page with the conversation and every step of the work as it happens, on this PC and (with Tailscale) your phone |
| `glasses update` | get the newest version (instead of `git pull`) |
| `glasses restart` | restart the voice program (instead of stop, then start) |
| `glasses improve history` | what it changed in itself |

## If something goes wrong

- **`py` isn't recognized:** close and reopen PowerShell. If it still isn't, use `python` instead of
  `py`.
- **`winget` hangs or isn't recognized:** skip it and use the websites. `glasses setup` tells you which
  ones (Node.js from nodejs.org, Tailscale from tailscale.com/download/windows).
- **Claude Code can't find Git Bash:** install Git (`winget install --id Git.Git -e`), then open a
  new PowerShell window.
- **`glasses doctor` says Tailscale is sharing an address "but it doesn't answer":** it now says why.
  The first request makes Tailscale fetch a security certificate, which can take up to a minute, so
  run `glasses doctor --quick` again. If it says the certificate isn't ready, open
  login.tailscale.com/admin/dns and click **Enable HTTPS**. If it says the PC can't look up the name,
  check **MagicDNS** is on there and that **Use Tailscale DNS settings** is ticked in the Tailscale
  menu (the icon near the clock).
- **The phone says it can't connect:** `glasses doctor`. The "phone can reach this PC" line says
  whether Tailscale is signed in on the PC, whether the login service is shared, and whether it
  answers. Also check Tailscale is on, on the iPhone.
- **"The voice program didn't finish starting" and the log says `401`:** LiveKit refused the keys,
  usually because the secret didn't paste right. On cloud.livekit.io make a new key (Settings → API
  Keys → Create key; the secret is shown once, so use its Copy button), then run `glasses stop`,
  `glasses livekit`, `glasses start`. If pasting into the prompt does nothing, type the secret by hand;
  nothing shows while you type, that's normal. A real secret is about 44 characters, and the prompt
  tells you if what arrived is far shorter.
- **"Agent left the call" the moment a call starts:** `glasses logs` says why. If it says
  `The directory name is invalid` (or the folder doesn't exist), the folder Claude Code was told to
  work in isn't there. Windows often keeps the Desktop inside OneDrive. `glasses start` now looks for
  it there and falls back to your home folder; use a folder that exists, for example
  `glasses start $HOME\Documents`.
- **The voice lags, mumbles or is hard to understand:** first find out which part it is.
  1. Take the glasses out of it: disconnect their Bluetooth in the iPhone's Settings and make a call on
     the phone's own speaker. If it's clear there, the muffling comes from Bluetooth phone-call audio,
     not from this software.
  2. Make a call that mumbles, then on the PC run `glasses logs problems`. It lists only the warnings
     and errors, one line each: a voice that failed and switched to the backup voice, "event loop
     blocked" (the PC was too busy to keep up), or errors from LiveKit.
  3. While on a call, open Task Manager (Ctrl+Shift+Esc) and look at CPU and Memory. Near 100% means the
     PC is the bottleneck. If the PC is on Wi-Fi, a network cable helps a lot.
- **It mishears you, or acts on something you didn't say:** `glasses transcripts` lists what it heard,
  how sure the speech-to-text was (1.00 is certain), and what it did. A `!` marks a sentence it didn't act
  on straight away: below about 0.6 it reads the sentence back and asks "Did you say...?", much lower it
  asks you to repeat, and a short burst of noise is ignored. To change how strict it is, set
  `GLASSES_MIN_CONFIDENCE` (for example `0.5`, in `%USERPROFILE%\.claude-glasses-bridge\voice.env`).
  `glasses doctor` also says how often it was unsure of your last 20 sentences.
- **In a noisy place it never answers, because it keeps listening:** loud background sound makes the
  voice detector think you are still talking, so the turn never ends. The voice program now ends a turn
  itself when the detector says you're talking but no new words have arrived for 2.5 seconds, and a
  sound that isn't a word (a cough, a glass, music) no longer interrupts it. For more help in a crowd:
  `glasses noise nc` removes background noise, and `glasses noise bvc` also removes other people's voices
  (both are LiveKit Cloud features that LiveKit may bill for; check livekit.com/pricing first). Undo with
  `glasses noise off`. You can also make the voice detector stricter by setting `GLASSES_VAD_THRESHOLD`
  (for example `0.65`; LiveKit's default is `0.5`) in `%USERPROFILE%\.claude-glasses-bridge\voice.env`.
- **The camera doesn't work well:** run `glasses lastlook`. It opens the last picture the glasses sent,
  which is exactly what Claude saw (dark? sideways? blurry? the wrong thing?). `glasses logs voice 60`
  has a `camera:` line for each look: how long it took, how many frames, brightness and sharpness, and a
  warning when the phone never sent a video track (Vision Claw isn't open, or the glasses aren't
  connected). A look now takes a few frames and keeps the sharpest, turns it upright, and leaves the
  camera on for 15 more seconds so follow-up questions are instant (`GLASSES_CAMERA_KEEP_S`, `0` for off
  at once). Simple questions are answered by the quick voice from the picture; anything that needs
  careful reading, a search or a decision goes to Opus with the same picture (`GLASSES_LOOK_QUICK=0`
  sends every look straight to Opus).
- **Calls connect but it never answers:** `glasses logs`, and `glasses doctor`.
- **Browser control doesn't work:** Chrome must be open, with the Claude extension signed in.
  Claude Code's Chrome control works on regular Windows, but **not** inside WSL, so don't run this
  there.

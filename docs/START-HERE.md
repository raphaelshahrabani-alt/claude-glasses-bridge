# Start here: your own Claude glasses

This sets up a voice assistant on your Meta Ray-Ban glasses that is Claude Code itself, running on your own PC. You
talk; it answers out loud, reads and writes your email, looks things up, works in your files, sees through the
glasses camera when you ask it to look, and knows about you and your businesses. It also looks after itself: it
learns from your calls and updates itself.

Everything is yours: your PC, your accounts, your keys. Nothing goes through anyone else's.

It takes an afternoon. Do the parts in order. Each command goes into **PowerShell** (press the Windows key, type
`PowerShell`, press Enter): paste it and press Enter.

## What you need

| | Cost |
| - | - |
| **Meta Ray-Ban glasses** and an **iPhone** | |
| **A Windows PC** that can stay on (a laptop plugged in is fine) | |
| **A Claude plan** with Claude Code (claude.ai): Pro works, Max if you'll use it a lot | Pro or Max |
| **LiveKit Cloud** (carries the call between phone and PC): cloud.livekit.io | free tier |
| **Deepgram** (hears you, and speaks): deepgram.com | free sign-up credit |
| **Tailscale** (lets your phone reach your PC from anywhere, privately): tailscale.com | free |
| **A Mac with Xcode**, for an hour, to put the phone app on your iPhone (yours or a friend's) | |
| *Optional:* ElevenLabs (other voices): elevenlabs.io | free tier, then paid |

**Make the accounts first** (sign up with Google is fine):

1. **LiveKit:** sign up at cloud.livekit.io and create a project. Leave the page open; you'll need it in Part 1.
2. **Deepgram:** sign up at deepgram.com, then go to **API Keys** and create a key. Copy it somewhere for Part 2.
3. **Tailscale:** sign up at tailscale.com.

## Part 1: Install on the PC

**Git and Python**, from their websites:

- **Git:** git-scm.com/download/win → **Click here to download** → open it → **Next** on every screen → **Install**.
- **Python 3.12:** python.org/downloads/release/python-31210/ → scroll to *Files* → **Windows installer (64-bit)**.
  Open it and **tick "Add python.exe to PATH"** at the bottom before clicking **Install Now**.

Open a **new** PowerShell and check: `py --version` and `git --version` both print a version.

**Claude Code:**

```powershell
irm https://claude.ai/install.ps1 | iex
```

Close PowerShell, open a new one, type `claude`, press Enter, and log in with your Claude account. When you see the
prompt, type `/exit`.

**This software:**

```powershell
cd $HOME
git clone https://github.com/raphaelshahrabani-alt/vision-claw claude-glasses-bridge
cd claude-glasses-bridge
py glasses.py setup
```

Setup installs what's missing (Node.js, Tailscale; click **Yes** when Windows asks) and then asks for:

- **The LiveKit address, key and secret:** on cloud.livekit.io, in your project, **Settings → API Keys → Create
  key**. Copy the **secret** right away: it is shown only once. The address looks like `wss://something.livekit.cloud`.
- **An access code:** press Enter to make one. **Write it down**: you type it into the phone app.

If it ends with **Still to do**, do those things and run `py glasses.py setup` again; it skips what's done.

**Make `glasses` work from anywhere** (paste once):

```powershell
$p = [Environment]::GetEnvironmentVariable('Path','User'); [Environment]::SetEnvironmentVariable('Path', "$p;$HOME\claude-glasses-bridge", 'User')
```

Close PowerShell and open a new one. From now on every command starts with `glasses`.

## Part 2: Hearing, voice, and who you are

```powershell
glasses key DEEPGRAM_API_KEY
glasses pick-voice free
glasses profile
```

- **`glasses key`** asks for the Deepgram key (paste it; nothing shows while you paste, that's normal) and checks it.
- **`glasses pick-voice free`** plays voices on the PC's speakers. Type a number to hear one; while it plays, `f`
  makes it faster and `s` slower; `y` keeps it.
- **`glasses profile`** asks short questions: your name, what you do, your time zone, your businesses (what each does,
  its website, competitors to watch) and news topics. Press Enter to skip any. This is how it knows you.

*Optional:*

- **Email:** `glasses email add you@gmail.com --name "Your Name"` for each account. For Gmail it needs an **app
  password** (myaccount.google.com/apppasswords, which needs 2-Step Verification on). It never sends anything
  without asking you first.
- **Your Chrome:** install the **Claude** extension in Chrome and sign in; then in PowerShell run `claude`, type
  `/chrome`, choose **Enabled by default**, then `/exit`.
- **ElevenLabs voices:** `glasses key ELEVEN_API_KEY`, then `glasses pick-voice`.

## Part 3: Let the phone reach the PC

1. Open **Tailscale** from the Start menu and sign in.
2. In a browser, go to **login.tailscale.com/admin/dns**: check that **MagicDNS** is on, and click **Enable HTTPS**.
3. In PowerShell:

   ```powershell
   glasses start $HOME\Documents
   glasses phone
   ```

   `glasses start` starts everything; Claude Code works in the folder you give it (Documents here). `glasses phone`
   prints your PC's private address, like `https://my-pc.tail1234.ts.net`. **Write it down.** (If it prints a link
   instead, open it, approve, and run `glasses phone` again.)
4. On the **iPhone**, install **Tailscale** from the App Store, sign in with the same account, and leave it on.

## Part 4: Keep it always on

```powershell
glasses autostart on
```

It now starts by itself when you sign in to Windows, comes back if it stops, and the PC never sleeps while plugged
in. Also:

- **Automatic sign-in** (so it comes back after a restart with nobody there; only if the PC is somewhere private):
  press **Windows + R**, type `netplwiz`, untick *Users must enter a user name and password*, OK, enter your password.
- **Tailscale:** click its icon near the clock → settings → tick **Run unattended**.
- **A laptop:** Control Panel → Power Options → *Choose what closing the lid does* → **Do nothing** when plugged in.

## Part 5: The app on your iPhone

The phone app is **VisionClaw**. It isn't on the App Store, so it is built in Xcode on a Mac and put on your phone
with a cable. That needs a Mac for about an hour.

**Easiest: on the Mac of the friend who gave you this** (they already have the app building):

1. On your iPhone: **Settings → Privacy & Security → Developer Mode** → on (it restarts). If the switch isn't
   there yet, it appears after the next step.
2. On their Mac, in Xcode: **Xcode → Settings → Accounts** → **+** → add **your** Apple ID.
3. Click the blue **CameraAccess** project → **CameraAccess** target → **Signing & Capabilities**: **Team** = your
   name (Personal Team), and change the **Bundle Identifier** to something of your own, like
   `com.yourname.visionclaw`.
4. Plug in your iPhone, pick it at the top of Xcode, press **⌘R**.
5. The first time, the iPhone blocks the app: **Settings → General → VPN & Device Management** → your Apple ID →
   **Trust**. Press ⌘R again.

Afterwards, the Mac's owner sets **Team** and **Bundle Identifier** back to their own before building their own app
again.

**With your own Mac:** from [the iPhone guide](../integrations/visionclaw/IPHONE.md), do section 1 (only Homebrew,
Node and Python, and Xcode), section 2 and section 6. Section 2 needs this software on the Mac too, for one file:
`git clone https://github.com/raphaelshahrabani-alt/vision-claw ~/claude-glasses-bridge`. Skip the rest of that guide:
it is for running everything on a Mac, and your PC does that.

**Every 7 days** the app stops opening: that's Apple's rule for a free Apple ID. Plug in and press ⌘R in Xcode again.
(A paid Apple Developer account, $99 a year, makes it last a year.)

**Connect the app to your PC:** open VisionClaw, skip Google sign-in, open **"Have an access code or your own
gateway?"**, enter your **PC's address** from Part 3 and your **access code** from Part 1, and submit. When iOS asks
to find devices on your network, tap **Allow**.

**The glasses:** in the **Meta AI** app, Settings → App Info → tap the version number 5 times, go back, turn on
**Developer Mode**. Then in VisionClaw, **Start Streaming** connects the glasses.

## Part 6: First call

```powershell
glasses doctor
```

It checks every piece and says what to fix (a ✗ comes with the fix). When it's all ✓, start a call from VisionClaw
and say "hey, can you hear me?". Then try "what's in my inbox?", "what's new with my businesses?", or "look at this"
while looking at something.

## Living with it

- **It updates itself.** Every few minutes it checks for a new version, tests it, and installs it once no call is
  going on. These updates come from the GitHub page above, run by the friend who shared it, and they run on your PC
  with access to your email and files. If you'd rather install updates only when you choose:
  `glasses settings GLASSES_AUTO_UPDATE 0`, and then `glasses update` whenever you want one.
- **It fixes itself.** Say "you keep mishearing that name", "talk faster", "remember that I like short answers",
  "fix yourself" or "undo that". A few minutes after each call it also goes over the call by itself and learns. A
  change to its own code is only applied when you say "apply the fix". Its changes stay on your PC.
- **See what it's doing:** `glasses live` opens a page with the conversation and every step of the work (what it
  searched, which file or website it opened, what it found) as it happens. It prints a link for your phone too; the
  page asks for your access code once.
- **It asks before acting for you.** It never sends, posts, buys or deletes anything without asking out loud and
  hearing a clear yes.
- **If something's wrong:** run `glasses doctor`. For the details of every part, see [the full PC guide](WINDOWS.md),
  and its "If something goes wrong" section.

| Everyday commands | |
| - | - |
| `glasses doctor` | check everything |
| `glasses live` | watch the conversation and the work as it happens |
| `glasses restart` | restart the voice program |
| `glasses stop` / `glasses start` | stop it / start it again |
| `glasses pick-voice free` | change the voice |
| `glasses profile` | update what it knows about you |
| `glasses improve history` | what it changed in itself |
| `glasses help` | every command |

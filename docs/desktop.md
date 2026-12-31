# What's built in

These are part of the Monolith image itself, so there's nothing to install and
they update along with Monolith.

- [Boot menu](#boot-menu)
- [Startup screen](#startup-screen)
- [The terminal](#the-terminal)
- [Browsers](#browsers)
- [Email](#email)
- [OpenDeck](#opendeck)
- [Node.js](#nodejs)
- [Homebrew](#homebrew)
- [NetBird](#netbird)
- [Waywallen wallpapers](#waywallen-wallpapers)
- [Update reminder](#update-reminder)
- [Monolith News](#monolith-news)

## Boot menu

When the computer starts, GRUB lists the builds you can start: the newest one,
the one before it, and your firmware's setup. Monolith styles that menu with its
logo, puts the entries in the middle of the screen and waits five seconds before
it starts the first one. Any key stops the countdown.

The look is kept on `/boot`, which isn't part of the image. Monolith copies it
there when the computer starts, so after the update that brings it, or changes
it, you see it from the second start on. Going back to an earlier build leaves
the menu as it is.

`monolith boot-menu off` brings back GRUB's plain list, shown for one second,
and `monolith boot-menu on` returns to Monolith's look. A GRUB password set with
`grub2-setpassword` stays either way. Settings of your own, such as a longer
wait (`set timeout=10`), go in `/boot/grub2/custom.cfg`, which GRUB reads last.

On a screen that is 1800 pixels tall or more, such as a 4K monitor, the menu
would come out small, so Monolith draws it larger. How depends on Secure Boot:

- With Secure Boot off, everything is drawn at twice the size and stays sharp.
- With Secure Boot on, GRUB may only use its one built-in size of text. So it
  shows the menu at half the screen's resolution and the screen scales it up.
  That is a little softer, and the screen changes mode once more on the way to
  the desktop.
- If the firmware doesn't offer that resolution, only the logo is drawn larger
  and the entries stay small.

`monolith boot-menu` says which of these your computer uses. Monolith reads the
screen's size each time the computer starts, so after you change the screen the
menu follows one start later. With Secure Boot on, a change to a smaller screen
can go unnoticed. If the menu looks soft after one, run
`monolith boot-menu off`, restart, and run `monolith boot-menu on`.

## Startup screen

While the computer starts, the screen shows Monolith's logo in the place the
boot menu had it. Three dots pulse under it until the login screen is ready.
Shutting down and restarting show the same screen.

Between the boot menu and the logo the screen is dark for a moment while Linux
loads.

If your disk is encrypted, the question for its passphrase takes the place of
the three dots, with a dot for every letter you type. The three dots come back
when you press Enter. If the passphrase was wrong, the question comes back.
The screen doesn't show whether Caps Lock is on.

Esc switches to the messages of the start, and Esc again brings the logo back.

On a screen that is 1800 pixels tall or more, everything is drawn at twice the
size, by the same rule as the boot menu. With more than one screen, each one
gets its own logo at its own size.

## The terminal

Monolith uses Ghostty with Fish, the Pure prompt and JetBrainsMono Nerd Font at 12
points. The first time you open Ghostty, Monolith creates its defaults in
`~/.config/ghostty/`, unless you already have a Ghostty configuration, which is
kept as it is. Your existing shell settings and the tools you installed keep
working.

### The greeting

New terminals start with Monolith's logo, your build and a tip. When an update is
waiting for a restart, or you haven't run `monolith update` for a week, it says that
instead of the tip.

To turn it off, run:

```
set -U fish_greeting
```

`set -e -U fish_greeting` brings it back. You can also put your own text in that
variable, or write your own `fish_greeting` function.

### No Konsole

Konsole isn't included. If you want it, install
[Konsole from Flathub](https://flathub.org/apps/org.kde.konsole) through Bazaar. If
Konsole was your default terminal, either install it that way or pick Ghostty under
**System Settings → Default Applications**. The terminal panels in Dolphin (F4)
and Kate keep working.

DrKonqi, KDE's crash report window, is left out too, because Fedora's package for
it needs Konsole. `coredumpctl list` still shows programs that crashed.

### Themes

The terminal starts in Monolith's own colors, a dark theme with the greys and the
amber of Monolith News. The theme is called `Monolith`.

Before that, the default was Gruvbox. If you never changed your Ghostty settings,
an update switched them to the new theme. If you did, Monolith left them alone. To
switch yourself, open `~/.config/ghostty/config.ghostty`, change the `theme` line to
this and reload with Ctrl+Shift+Comma:

```
theme = Monolith
```

Older builds don't have this theme. If you go back to one, Ghostty shows an error
when it opens, because it can't find the theme. Press **Ignore** and it works, in
Ghostty's own colors.

Ghostty comes with 555 themes: Monolith's own, the full Tinted Terminal catalog,
including 19 Gruvbox variants, and the four official Catppuccin themes. Terra's
Ghostty package leaves out the upstream theme collection, so Monolith adds these
catalogs, along with their MIT licenses.

Browse and preview them with `ghostty +list-themes`. To use one, put its name in the
`theme` line. `theme = base16-gruvbox-dark-medium` brings Gruvbox back.

Want Ghostty's own original collection, with names like `Gruvbox Dark`? Install
[Ghostty Themes](software.md#ghostty-themes) from `monolith`.

### Window size

Ghostty remembers its last normal window size across logins and reboots. A KWin
script saves the size, and a window rule restores it when Ghostty opens. Your own
window rules take priority.

To stop saving the size, turn off **Remember Ghostty Window Size** in Plasma's KWin
Scripts settings. To change or stop restoring it, edit or remove the
**Ghostty: remember window size** rule in Window Rules. Monolith won't recreate the
rule once you've removed it.

## Browsers

Monolith comes with two web browsers. Brave Origin is the default: links open
in it, and it's pinned to the panel, or to the dock on COSMIC.

[Helium](https://helium.computer/) is the second one. It's built on Chromium and
blocks ads and trackers without any setup. Start it from the app launcher. To
have links open in Helium, pick it as the web browser under **Default
Applications** in your desktop's settings.

Helium is still in beta. It has no password manager and no sync of its own, so
use your password manager's extension. Extensions from the Chrome Web Store
work in it.

## Email

Monolith comes with [Flectar Mail](https://flectar.com/mail/), an app for mail,
calendars and contacts. Email links open in it.

It's still in beta, and some messages may not look right yet. Gmail accounts
need an [app password](https://support.google.com/accounts/answer/185833) for
now, and Google only offers those with 2-Step Verification turned on.

Monolith used to come with Thunderbird. If you already have it, it stays on your
computer and keeps updating. If you don't, you can install it from Bazaar. To
have email links open in Thunderbird, pick it as the email app under **Default
Applications** in your desktop's settings.

To move from Thunderbird to Flectar Mail, choose **Import accounts and mail** on
its first screen. It brings over your accounts, but not your passwords.

New versions of Flectar Mail arrive with Monolith updates. It may tell you about
one before it reaches you; you can turn that check off in its settings, under
**About**.

## OpenDeck

[OpenDeck](https://github.com/nekename/OpenDeck) is an app for the Elgato Stream
Deck that runs most plugins made for Elgato's own Stream Deck software. Monolith
builds OpenDeck's official release into the image, pinned to a version and checked
against its checksum.

Plug in your Stream Deck and start OpenDeck; there's no setup. Monolith includes
the device rules OpenDeck needs, so every Stream Deck model it supports works,
including the newer MK.2 with scissor keys, the Plus XL and the modules.
**Start at login** in OpenDeck's settings works too.

Plugins built on Node.js use the [Node.js](#nodejs) that Monolith includes, and
plugins built only for Windows use Wine, which is included as well. OpenDeck keeps
its profiles, plugins and settings in `~/.config/opendeck` and its logs in
`~/.local/share/opendeck/logs`.

New OpenDeck releases arrive with Monolith updates. OpenDeck may tell you about a
release before it reaches you; turn off **Check for updates** in its settings to
stop that notice.

**Used the OpenDeck Flatpak from Monolith Software before?** Monolith moves you
over at your next login. It copies the Flatpak's profiles, plugins and settings to
the built-in OpenDeck, keeps **Start at login** on if you had it on, and uninstalls
the Flatpak. The Flatpak's own copy of your data stays in
`~/.var/app/me.amankhanna.opendeck` until you delete it. An OpenDeck Flatpak you
installed some other way, for example through Bazaar, is left alone; uninstall it
if you only want one OpenDeck.

## Node.js

Node.js 24 and npm are included. `npm install -g` installs packages into your own
account, in `~/.local` with their commands in `~/.local/bin`, so you don't need an
administrator password, and `monolith update` keeps them updated. To put them
somewhere else, set `prefix` in `~/.npmrc`. A Node.js from nvm, fnm or mise still
comes first in your shell.

## Homebrew

[Homebrew](https://brew.sh) is a package manager for command-line tools. It
installs into its own folder instead of the system, so you don't need an
administrator password or a restart:

```bash
brew search ripgrep
brew install ripgrep
```

You can look through everything it has at
[formulae.brew.sh](https://formulae.brew.sh). For apps with a window, Flathub is
still the better place to look.

`monolith update` updates what you've installed with it. When a tool is also part
of Monolith, such as `git`, the system's copy is the one that runs. To use
Homebrew's instead, add an alias for it to your shell.

Homebrew only works for one account, the first one made on the computer. If you
had already installed it yourself in `/home/linuxbrew/.linuxbrew`, Monolith uses
that one and doesn't change it.

It sends anonymous usage statistics to its makers, and says so the first time.
`brew analytics off` turns that off.

To remove Homebrew and everything you installed with it, run
`sudo rm -rf /home/linuxbrew/.linuxbrew`. It won't come back with an update. If
you want it again later:

```bash
sudo rm /var/lib/monolith/homebrew-set-up
sudo systemctl restart monolith-homebrew-setup.service
```

## NetBird

[NetBird](https://netbird.io) puts your computers on one private network, so you
can reach them from anywhere. You need an account with NetBird, or a NetBird
server of your own. To connect this computer, run:

```bash
netbird up
```

It opens your browser so you can sign in. For a server of your own, add its
address: `netbird up --management-url https://netbird.example.com`. After that,
the computer connects by itself when it starts. `netbird status` shows whether
it's connected, and `netbird down` disconnects it.

Unless you change it, NetBird signs a computer out after 24 hours, and you have
to run `netbird up` on it again. If you want to reach a computer while you're
away, turn that off first: in NetBird's dashboard, open **Peers**, pick the
computer and switch off **Session Expiration**. NetBird has
[a guide for it](https://docs.netbird.io/manage/settings/enforce-periodic-user-authentication).

NetBird leaves your network alone until you sign in. New versions arrive with
Monolith updates. Only the command is included, not NetBird's desktop app.

### Keeping Tailscale

Monolith used to come with Tailscale. The update that brings NetBird takes it
out, so the computer leaves your tailnet when it restarts. If you'd rather stay
with Tailscale, install it yourself after that restart:

```bash
sudo curl -o /etc/yum.repos.d/tailscale.repo https://pkgs.tailscale.com/stable/fedora/tailscale.repo
rpm-ostree install tailscale
systemctl reboot
```

Then turn it on:

```bash
sudo systemctl enable --now tailscaled
```

Your sign-in stays on the computer, so you shouldn't need to log in again. If
Tailscale is the only way you reach a computer, don't restart it into the update
until you can sit down at it.

Use only one of the two at a time. Both give your computers addresses from the
same range, and Tailscale blocks everything in that range that isn't its own. So
NetBird stops working while Tailscale is connected.

## Waywallen wallpapers

Monolith includes the
[Waywallen KDE companion plugin](https://github.com/waywallen/waywallen-display),
built in from a pinned upstream package that's checked against its checksum. The
Waywallen app itself is optional: install `org.waywallen.waywallen` from Flathub
through Bazaar.

To use it, open Waywallen, right-click the desktop, choose
**Configure Desktop and Wallpaper…**, pick **Waywallen** as the wallpaper type and
apply it. Do this for each screen you want Waywallen to control. Monolith doesn't
change your current wallpaper or autostart settings.

If you installed the `org.waywallen.kde` plugin yourself, your copy takes priority
over Monolith's. To use the built-in one, remove just your copy with
`kpackagetool6 --type Plasma/Wallpaper --remove org.waywallen.kde` (without `sudo`
or `--global`), then log out and back in.

## Update reminder

The system and your Flatpaks update by themselves every day. `monolith update`
(or just `update` or `upgrade`) updates the rest: apps from `monolith`,
Distrobox containers, and developer tools such as rustup and Claude Code.

If `monolith update` hasn't finished a run for a week, a notification at login
reminds you, at most once a week. **Update now** opens Ghostty and runs
`monolith update`, and keeps the window open afterwards so you can read the
summary. A new account gets its first reminder a week after its first login at
the earliest.

Every run that gets through all its steps counts, even one where some steps
failed. A run you stop with Ctrl+C, or one limited with `--only`, doesn't. To
turn the reminder off, disable **Monolith Update Reminder** in Plasma's Autostart
settings. The reminder keeps its timestamps in
`~/.local/state/monolith/update-reminder/`.

## Monolith News

Monolith News shows project announcements, such as things you need to do and
notable changes. It lists all announcements beside the one you're reading and marks
the ones you haven't opened yet.

The top of the window shows whether Monolith is up to date. **Update** runs
`monolith update` and shows its progress there. You can close the window while
it works. Once a new build is downloaded the button says **Restart to finish**,
and it asks before it restarts. **What changed** opens the build's release notes.

The list shows which announcements come with your next update or restart, and
which are already on this computer. When an announcement is about one app from
`monolith`, **Install** opens a terminal and installs it.

At login it downloads [`news/announcements.toml`](../news/announcements.toml) from
the `main` branch and opens only if there's an announcement you haven't dismissed.
Closing the window dismisses what it showed. To read older announcements, open
**Monolith News** from the application menu.

To stop the login check, turn off **Show at login** in the window, or disable
Monolith News in Plasma's Autostart settings. What you've read and dismissed is
saved in `~/.local/state/monolith/news/`.

### Publishing an announcement

Add an entry with a new `id` at the top of `news/announcements.toml`. The comment
at the top of that file explains every field, including the optional category,
**Get it** steps, note and `since`. Changes reach users as soon as they're merged, without
an image rebuild. Editing an existing entry doesn't show it again to people who
dismissed it; publish a new `id` for that.

Preview your change before opening a pull request:

```bash
files/system/usr/bin/monolith-news --preview news/announcements.toml
```

## The COSMIC editions

The COSMIC editions are built on Fedora COSMIC Atomic instead of Kinoite. The
kernel, the `monolith` command, updates, the boot menu, the startup screen,
OpenDeck, Node.js and Monolith News are the same as on KDE. What's different:

- The terminal is COSMIC Terminal, set up to start Fish with the JetBrains Mono
  Nerd Font and Monolith's colors, like Ghostty on KDE. Gruvbox Dark Medium is in
  its settings too, as another color scheme. Ghostty and its themes aren't
  installed, so `monolith` doesn't list Ghostty Themes there.
- COSMIC Terminal leaves thin gaps between block characters, so Monolith's logo
  and the pictures in `monolith update` are drawn from whole cells there. They
  look a little blockier than on KDE.
- The terminal always opens at COSMIC's own size. COSMIC has no setting for it
  yet.
- The update reminder at login and the Waywallen wallpaper plugin are KDE only.
- Bazaar is the app store, as on KDE. COSMIC Store is removed.
- COSMIC's own wallpapers and themes come from Monolith, because Fedora doesn't
  package them yet. You'll find the themes in Settings, under Appearance.

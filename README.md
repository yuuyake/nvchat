# nvchat 
<img width="2519" height="1229" alt="image" src="https://github.com/user-attachments/assets/77490e2b-b019-441b-98e3-f30beadd0f0b" />

> **Still in Work:** `nvchat` is actively being updated and fixed!

An open-source terminal & desktop AI CLI for [build.nvidia.com](https://build.nvidia.com) (NVIDIA NIM), built for **Linux & macOS**.

## Download & Install

`install.sh` automatically installs required system packages, sets up an isolated Python environment (**PyAutoGUI**, **pynput**, **OpenCV**, **Pillow**), and installs the **Moli** headless browser:

```bash
git clone https://github.com/yuuyake/nvchat.git ~/nvchat
cd ~/nvchat
chmod +x nvchat install.sh
bash install.sh
source ~/.bashrc
```

*(Supports Debian/Ubuntu/Mint `apt`, Fedora `dnf`, Arch `pacman`, openSUSE `zypper`, and macOS `brew`.)*

## Set Your API Key

Get a free API key at [build.nvidia.com/settings/api-keys](https://build.nvidia.com/settings/api-keys), then run:

```bash
nvchat --set-key
```

Or export it in your shell profile (`~/.bashrc` or `~/.zshrc`):

```bash
export NVIDIA_API_KEY="nvapi-your-key-here"
```

## Update

```bash
nvchat --update
```
*(Or type `/update` inside `nvchat` to pull updates and install any new packages.)*

## Uninstall

**Remove `nvchat` (keep your saved API key & conversations):**

```bash
rm -f ~/.local/bin/nvchat
rm -rf ~/nvchat ~/.local/share/nvchat /tmp/nvchat_sessions /tmp/nvchat_screens
```

**Full uninstall (also deletes your API key, history, stats & saved conversations):**

```bash
rm -f ~/.local/bin/nvchat
rm -rf ~/nvchat ~/.local/share/nvchat ~/.config/nvchat /tmp/nvchat_sessions /tmp/nvchat_screens
```

## Notice
Before u come at me and tell me that this is all Ai made, no this not all Ai-made. Ai has been used for scripts that needed to be fixed and also for new Updates. 30-40% of this Project is vibecoded 

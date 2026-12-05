# nvchat

CLI tool for talking to [build.nvidia.com](https://build.nvidia.com) AIs on le Terminal.

## Download & Install

```bash
sudo apt update && sudo apt install -y xdotool scrot wmctrl tmux
git clone https://github.com/yuuyake/nvchat.git ~/nvchat
cd ~/nvchat
chmod +x nvchat install.sh
bash install.sh
grep -qxF 'export PATH="$HOME/.local/bin:$PATH"' ~/.bashrc || echo 'export PATH="$HOME/.local/bin:$PATH"' >> ~/.bashrc
source ~/.bashrc
```

## Set Your API Key

Get a free API key at [build.nvidia.com/settings/api-keys](https://build.nvidia.com/settings/api-keys), then run:

```bash
nvchat --set-key
```

Or export it in `~/.bashrc`:

```bash
export NVIDIA_API_KEY="nvapi-your-key-here"
```

## Uninstall

**Remove `nvchat` (keep your saved API key & conversations):**

```bash
rm -f ~/.local/bin/nvchat
rm -rf ~/nvchat /tmp/nvchat_sessions /tmp/nvchat_screens
```

**Full uninstall (also deletes your API key, history, stats & saved conversations):**

```bash
rm -f ~/.local/bin/nvchat
rm -rf ~/nvchat ~/.config/nvchat /tmp/nvchat_sessions /tmp/nvchat_screens
```

** Preview of the cli tool working **
<video controls>
  <source src="https://github.com/yuuyake/nvchat/blob/main/Repo%20Stuff/New%20project.webm" type="video/webm">
</video>


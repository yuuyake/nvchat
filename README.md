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

**Showcase of the cli tool working** (idk why but the video froze up in 3x speed thing, ill try to provide a better video soon)

[Showcase](https://github.com/user-attachments/assets/44643a02-d048-48c0-973f-59ca94e84d64)

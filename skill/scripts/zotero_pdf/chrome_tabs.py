"""Own a Chrome tab through its scripting API; no injected JavaScript/settings."""
import subprocess

from .model import PDFError


# URLs and IDs are passed as argv, never interpolated into AppleScript source.
SCRIPT = '''on run argv
  set operation to item 1 of argv
  tell application "Google Chrome"
    if operation is "create" then
      set normalWindows to every window whose mode is "normal"
      if (count of normalWindows) is 0 then
        set w to make new window with properties {mode:"normal"}
        set t to active tab of w
      else
        set w to item 1 of normalWindows
        set previousIndex to active tab index of w
        set t to make new tab at end of tabs of w with properties {URL:"about:blank"}
        set active tab index of w to previousIndex
      end if
      return (id of t as text)
    end if
    if operation is "urls" then
      -- URLs of tabs whose URL starts with the given prefix only.
      set found to {}
      repeat with w in windows
        repeat with t in tabs of w
          if (URL of t) starts with (item 2 of argv) then set end of found to (URL of t)
        end repeat
      end repeat
      set AppleScript's text item delimiters to linefeed
      return found as text
    end if
    if operation is "find" then
      -- Return only the IDs of tabs whose URL starts with the given prefix;
      -- other tabs' URLs never leave Chrome.
      set found to {}
      repeat with w in windows
        repeat with t in tabs of w
          if (URL of t) starts with (item 2 of argv) then set end of found to (id of t as text)
        end repeat
      end repeat
      set AppleScript's text item delimiters to ","
      return found as text
    end if
    set targetID to item 2 of argv
    repeat with w in windows
      repeat with n from 1 to count of tabs of w
        set t to tab n of w
        if (id of t as text) is targetID then
          if operation is "status" then
            return (URL of t) & linefeed & (loading of t as text)
          else if operation is "navigate" then
            set URL of t to item 3 of argv
          else if operation is "foreground" then
            set active tab index of w to n
            set index of w to 1
            activate
          else if operation is "close" then
            close t
          else if operation is "save" then
            -- In Chrome's PDF viewer this writes the raw PDF bytes (Chrome may
            -- append its own extension to the requested path).
            save t in POSIX file (item 3 of argv) as "only html"
          end if
          return "ok"
        end if
      end repeat
    end repeat
    error "Downloader tab is closed" number -5000
  end tell
end run
'''


class ChromeTab:
    def __init__(self, identity=None):
        self.id = str(identity) if identity is not None else None

    def _call(self, operation, *args):
        try:
            result = subprocess.run(["osascript", "-", operation, *map(str, args)], input=SCRIPT,
                                    text=True, capture_output=True, timeout=10, check=True)
            return result.stdout.strip()
        except (subprocess.SubprocessError, OSError) as error:
            raise PDFError("Cannot observe the downloader's Chrome tab through Apple Events") from error

    def create(self):
        self.id = self._call("create")
        if not self.id.isdigit():
            raise PDFError("Chrome did not return a valid tab identifier")
        return self

    def status(self):
        url, _, loading = self._call("status", self.id).rpartition("\n")
        return url, loading == "true"

    def navigate(self, url):
        self._call("navigate", self.id, url)

    def foreground(self):
        self._call("foreground", self.id)

    def close(self):
        self._call("close", self.id)

    @classmethod
    def find(cls, prefix):
        """Tabs whose URL starts with prefix (IDs only)."""
        ids = cls()._call("find", prefix)
        return [cls(i) for i in ids.split(",") if i.strip().isdigit()]

    @classmethod
    def urls(cls, prefix):
        """URLs of tabs whose URL starts with prefix (nothing else leaves Chrome)."""
        return [u for u in cls()._call("urls", prefix).splitlines() if u.strip()]

    def save(self, path):
        """Save the tab's current document (the raw PDF when Chrome shows it inline)."""
        self._call("save", self.id, path)

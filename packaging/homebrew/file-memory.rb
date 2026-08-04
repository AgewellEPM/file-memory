# Homebrew formula DRAFT for a personal tap (repo: <user>/homebrew-<tap>, in Formula/).
# Shape: build-from-source formula (SketchyBar pattern) — formula builds are
# never quarantined, so the swiftc-built menu bar app needs NO notarization
# on this path. A prebuilt cask/DMG for non-Homebrew users is the separate,
# notarization-requiring track (see docs/DISTRIBUTION_ROADMAP.md).
#
# Interpreter choice: system /usr/bin/python3 (CLT) keeps the formula
# dependency-free and identical to the LaunchAgent/MCP design, which pins
# /usr/bin/python3 for stable TCC identity. Alternative for CLT-less users:
# depends_on "python@3.13" + rewrite_shebang (adds ~100MB, diverges from the
# launchd interpreter). Revisit at v1.
class FileMemory < Formula
  desc "Local-first file memory: auto-captures why files matter (local AI vision), natural-language ask, Finder tags, menu bar search"
  homepage "https://github.com/AgewellEPM/file-memory"
  url "https://github.com/AgewellEPM/file-memory/archive/refs/tags/v0.5.0.tar.gz"
  sha256 "REPLACE_ON_RELEASE"  # shasum -a 256 <tarball>
  license "MIT"

  depends_on :macos

  def install
    libexec.install Dir["*.py"], "bar", "launch_file_memory_mcp.command",
                    "launch_file_memory_repl.command", "launch_file_memory_ui.command"

    # Menu bar app: compiled here, so it is never quarantined (no Gatekeeper
    # wall, ad-hoc signature is sufficient). The app resolves the python
    # brain relative to its own bundle (libexec/bar/../.. == libexec).
    cd libexec/"bar" do
      system "bash", "build-filememory-bar.sh"
    end

    (bin/"file-memory").write <<~SH
      #!/bin/bash
      exec /usr/bin/python3 "#{libexec}/file_memory.py" "$@"
    SH
  end

  def caveats
    <<~EOS
      Start here:
        file-memory doctor              # health check
        file-memory agent install       # always-on capture (LaunchAgent)
        file-memory bar                 # menu bar search + ask

      Local AI metadata needs Ollama with a vision model:
        brew install ollama && ollama pull qwen3-vl

      macOS will ask for folder access the first time the agent watches
      Desktop/Downloads; grant Full Disk Access to /usr/bin/python3 for
      launchd operation (file-memory doctor explains the state).

      Privacy: 100% local by default; Gemini is explicit opt-in with your
      own key. See docs/PRIVACY.md.
    EOS
  end

  test do
    assert_match "file_memory", shell_output("#{bin}/file-memory --version")
  end
end

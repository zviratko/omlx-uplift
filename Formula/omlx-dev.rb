# omlx-dev: oMLX built FROM THE LOCAL uplift dev-src clone (DEV-3).
#
# The formula is deliberately dumb (DEV-context decision 2): it builds the
# tip of the `uplift-dev` branch of ~/.omlx/uplift/dev-src, which omlx-uplift
# materializes from the enabled build-scope patches (one commit per patch).
# Uncommitted changes in dev-src are invisible to brew — brew fetches into
# its own cache clone and resets to origin/uplift-dev (verified in
# download_strategy/git_download_strategy.rb). The ONLY rebuild path is:
#
#     omlx-uplift dev install
#
# which re-materializes first, stamps a unique build_version + build_commit
# into dev.json, then runs `brew install omlx-dev` (KEG-VERSIONED, see
# build_version below: every build is a NEW fake version, so brew installs
# it beside the live keg instead of `reinstall`, which moves the running
# keg out of the way BEFORE the multi-minute build).
#
# WHY `class OmlxDev < Omlx` needs re-declarations: Homebrew resets the
# stable/head SoftwareSpecs on subclassing (formula.rb `inherited`), so the
# DSL constants (head url, options, depends_on, resources, skip_clean) must
# be re-declared here; the METHODS (install, post_install, patch_xgrammar,
# fix_custom_kernel_rpaths, verify_custom_kernels) are inherited from
# jundot's formula unchanged. Keeping the class inheritance means upstream
# build-logic fixes land here for free; if jundot ever changes the DSL in a
# way that breaks this subclass, the fallback is vendoring the class body
# (documented in ~/hermes/uplift/in/DEV-context.md decision 4).
#
# DEC-1 (2026-10-20): this needs only the jundot/omlx TAP CHECKOUT (a git
# clone of the formula file) — never an installed vanilla omlx keg. The
# uplift formula likewise dropped its depends_on omlx; a dev-only machine
# installs and mounts entirely without vanilla.
require "json"

module OmlxDevConstants
  # Declared identically to jundot/omlx — keep in sync (verified 2026-09-24).
  OMLX_FORMULA_PATH = "#{HOMEBREW_LIBRARY}/Taps/jundot/homebrew-omlx/Formula/omlx.rb".freeze

  def self.dev_config
    path = File.expand_path("~/.omlx/uplift/dev.json")
    data = JSON.parse(File.read(path))
    data.is_a?(Hash) ? data : {}
  rescue
    {}
  end

  def self.src_path(cfg)
    File.expand_path(cfg["src_path"] || "~/.omlx/uplift/dev-src")
  end

  # KEG-VERSIONED (user 2026-10-20): a FAKE per-build version instead of a
  # HEAD keg. `brew reinstall` unlinks and renames the LIVE keg away BEFORE
  # the multi-minute source build (reinstall/reinstall.rb `backup keg`) —
  # for that whole window opt/omlx-dev dangles and a crash cannot restart.
  # With a unique version per build, uplift runs a plain `brew install`:
  # brew builds the new keg while the old one keeps serving, installs it at
  # its own Cellar/<version> directory, and switches links at the end (ms).
  # Previous binaries simply stay in Cellar — rollback is a symlink switch
  # (omlx-uplift dev use), and two builds of ONE commit are two distinct
  # versions (recompiles and patch-set changes never share bytes).
  # `omlx-uplift dev install` stamps build_version into dev.json right
  # before running brew. A manual bare `brew install` (bootstrap path)
  # derives a stable version from the branch tip instead.
  def self.build_version(cfg)
    v = cfg["build_version"].to_s.strip
    return v unless v.empty?

    src = src_path(cfg)
    br = cfg["formula_branch"] || "uplift-dev"
    stamp = begin
      Utils.popen_read("git", "-C", src, "log", "-1",
                       "--date=format:%Y%m%d.%H%M%S",
                       "--format=%cd.%h", br).strip
    rescue StandardError
      ""
    end
    stamp.empty? ? "0.manual" : stamp
  end
end

# Load jundot's formula by PATH — plain `brew` may resolve formulas via the
# API without ever loading the file, so the class may not be defined yet.
# E2E-2 (first-run test 2026-10-22): this guard used top-level `odie`, which
# does not exist inside Formulary's module_eval — any load of this file with
# the jundot tap missing (brew unpin, brew options, …) printed a Ruby stack
# trace instead of the fix below. `raise` always works; brew shows it as
# "Error: <message>".
unless defined?(Omlx)
  unless File.exist?(OmlxDevConstants::OMLX_FORMULA_PATH)
    raise "omlx-dev needs the jundot/omlx tap checked out at " \
          "#{OmlxDevConstants::OMLX_FORMULA_PATH}; run: brew tap jundot/omlx " \
          "https://github.com/jundot/omlx && brew trust jundot/omlx"
  end
  require OmlxDevConstants::OMLX_FORMULA_PATH
end

class OmlxDev < Omlx
  desc "LLM inference server (omlx) built from the local uplift dev-src branch"
  homepage "https://github.com/zviratko/omlx"
  license "Apache-2.0"

  # KEG-VERSIONED source spec (see OmlxDevConstants.build_version): the
  # per-build fake version + a git STABLE url at the local clone. This is
  # what makes a plain `brew install omlx-dev` build the branch tip into
  # its own Cellar directory — the old head-only shape forced
  # `install --HEAD`/`reinstall`, and reinstall moves the LIVE keg away
  # before the build even starts. `head` stays as the manual escape hatch.
  def self.dev_source(cfg)
    br = cfg["formula_branch"] || "uplift-dev"
    sha = cfg["build_commit"].to_s.strip
    sha = "" unless sha.match?(/\A[0-9a-f]{40}\z/)
    opts = { using: :git, branch: br }
    opts[:commit] = sha unless sha.empty?
    ["file://#{OmlxDevConstants.src_path(cfg)}", opts]
  end

  def self.dev_src
    OmlxDevConstants.src_path(OmlxDevConstants.dev_config)
  end

  def self.dev_branch
    OmlxDevConstants.dev_config["formula_branch"] || "uplift-dev"
  end

  _dev_cfg = OmlxDevConstants.dev_config
  _dev_url, _dev_opts = dev_source(_dev_cfg)
  version OmlxDevConstants.build_version(_dev_cfg)
  url _dev_url, **_dev_opts

  head "file://#{OmlxDevConstants.src_path(OmlxDevConstants.dev_config)}",
       branch: OmlxDevConstants.dev_config["formula_branch"] || "uplift-dev",
       using:  :git

  # Re-declared (see header): same flags as jundot/omlx so receipt-based
  # option reuse works the same way.
  option "with-custom-kernel",
         "Build native custom kernels for Bonsai, GLM-5.2, MiniMax M3 and Qwen3.5/3.6/4 acceleration"
  option "with-grammar", "Install xgrammar for structured output (requires torch, ~2GB)"
  option "with-python312", "Build the libexec venv on python 3.12 instead of 3.11"
  option "with-python313", "Build the libexec venv on python 3.13 instead of 3.11"
  option "with-python314", "Build the libexec venv on python 3.14 instead of 3.11"

  depends_on "rust" => :build
  # Mirror of the parent's #6566 line: Homebrew resets the DSL on
  # subclassing, so the parent's conditional xcode dependency does NOT
  # inherit and must be re-declared here (same reason as the depends_on
  # block below).
  depends_on xcode: :build if build.with?("custom-kernel")
  depends_on arch: :arm64
  depends_on macos: :sequoia
  depends_on "python@3.11"
  # --with-python3XX: REQUIRED to be DECLARED depends_on (conditional:
  # build.with? works in the class body), not just a PATH pick - Homebrew
  # superenv strips -I include paths of UNDECLARED formulae, and omlx's
  # nanobind C++ wheel then dies on 'Python.h not found' (proven the hard
  # way, 2026-10-27 trial). Conditional so a 3.11 build pulls NOTHING new.
  depends_on "python@3.12" if build.with?("python312")
  depends_on "python@3.13" if build.with?("python313")
  depends_on "python@3.14" if build.with?("python314")

  on_macos do
    skip_clean "libexec" if MacOS.version >= "27"
  end

  # Same resources as jundot/omlx (subclass specs start empty - re-declared).
  # SYNC-1 fire 18: the `resource "mlx-audio"` re-declaration is GONE. Upstream
  # 9de79bc deleted its own resource and switched install() to
  # `buildpath[audio]` / `[audio,grammar]`, so the inherited install() never
  # stages a mlx-audio resource any more - ours was dead weight that made
  # `brew fetch` clone a repository upstream no longer uses (and 54877cf moved
  # that dependency Blaizzy -> Neywa-Labs, so the URL here was stale twice
  # over). The UP-60 guard compares resources that EXIST on both sides, so a
  # deleted one cannot mask skew. If a future parent install() stages a
  # resource again, re-declare it with the parent's exact coordinate.
  resource "en-core-web-sm" do
    url "https://github.com/explosion/spacy-models/releases/download/" \
        "en_core_web_sm-3.8.0/en_core_web_sm-3.8.0-py3-none-any.whl"
    sha256 "1932429db727d4bff3deed6b34cfc05df17794f4a52eeb26cf8928f7c1a0fb85"
  end

  # Own service block (decision 4/6): different label, own binary, port and
  # data root diverted via env, and a log path that CANNOT collide — `var`
  # is the shared HOMEBREW_PREFIX/var, so omlx.log would clash.
  # Port/base_path come from dev.json (DEV-4); edits need
  # `brew services restart omlx-dev` — brew regenerates the launchd plist
  # from this block at start time.
  service do
    dev_cfg = OmlxDevConstants.dev_config
    port = dev_cfg["port"] || 8001
    base = dev_cfg["base_path"] || "~/.omlx-dev"
    # LOST-INTERPRETER GUARD (user report 2026-12-03): bin/omlx-dev is a
    # Python script whose shebang points INTO the keg's libexec venv, and
    # that venv's python is a symlink onto a brew python formula. When the
    # formula is uninstalled or upgraded away, the shebang target dies and
    # launchd's exec fails BEFORE any process exists - so NOTHING is ever
    # written to log_path or the server log; the failure was only findable
    # in macOS `log show`. Run through /bin/sh (always present) instead:
    # the check and the shell's own exec error go to error_log_path, and
    # the message names the fix. KeepAlive respawns keep retrying exactly
    # as before; only the visibility of the failure changes.
    bin_path = opt_bin/"omlx-dev"
    run ["/bin/sh", "-c", <<~SH]
      BIN='#{bin_path}'
      IF=$(head -n 1 "$BIN" 2>/dev/null | sed -e 's/^#!//' -e 's/ .*//')
      if [ -n "$IF" ] && [ ! -x "$IF" ]; then
        echo "omlx-dev: interpreter '$IF' is missing - a brew python was upgraded or removed under the keg. Rebuild the engine: omlx-uplift dev install --restart" >&2
        exit 1
      fi
      exec "$BIN" serve
    SH
    keep_alive true
    working_dir var
    # Parity with the vanilla formula (jundot/omlx#5936): without a
    # ProcessType key launchd throttles the job's CPU and I/O, and decode
    # stalls when other processes load the CPU. Interactive lifts that.
    process_type :interactive
    log_path var/"log/omlx-dev.log"
    error_log_path var/"log/omlx-dev.log"
    environment_variables PATH:           std_service_path_env,
                          OMLX_PORT:      port.to_s,
                          OMLX_BASE_PATH: File.expand_path(base),
                          # E2E-3 (2026-10-22): with a saved 0.0.0.0 host but
                          # no API key, omlx asks interactively to fall back
                          # to loopback — under launchd that prompt can never
                          # be answered and the service wedges ("Startup
                          # canceled", exit 1). The notice-path env makes omlx
                          # apply the fallback itself and write the why to
                          # this file instead of blocking.
                          OMLX_STARTUP_NOTICE_PATH: var/"startup-notice.txt",
                          # Same marker as the vanilla formula: launchd
                          # KeepAlive respawns the process (restart button),
                          # and with jundot/omlx#5179 (curated patch
                          # supervised-console-log) the console keeps only
                          # warnings and errors, so this never-rotated log
                          # holds failures, not a copy of server.log.
                          OMLX_SUPERVISED: "launchd"
  end

  # The python minor picked by --with-python3XX, nil for upstream's 3.11.
  def engine_python_choice
    picked = %w[3.12 3.13 3.14].select { |m| build.with?("python#{m.delete(".")}") }
    odie "pick only one --with-python3XX option, got #{picked.join(", ")}" if picked.length > 1
    picked.first
  end

  # jundot's install() creates the venv with a literal
  # `system "python3.11", "-m", "venv", libexec`. A PATH shim of that name
  # retargets it WITHOUT forking their build code; with no option this is a
  # no-op and the build is upstream's own. Upstream supports >=3.11,<3.15
  # since jundot/omlx#7396.
  def retarget_engine_python
    minor = engine_python_choice
    return if minor.nil?

    python = formula_opt_bin("python@#{minor}")/"python#{minor}"
    shim = buildpath/"uplift-py-shim"
    shim.mkpath
    File.symlink(python, shim/"python3.11")
    ENV.prepend_path "PATH", shim.to_s
    return if minor == "3.12"

    # misaki (Kokoro TTS) is the ONE dependency whose metadata refuses 3.13+:
    # 0.9.4, its last release, declares <3.13, so the [audio] extra cannot
    # resolve. Upstream CI does not see it (it installs [mcp] only). misaki is
    # pure python and its English G2P output is identical on 3.12, 3.13 and
    # 3.14 (checked 2027-01-02). Install that one pinned package first and let
    # the parent's pip step accept it as already satisfied; its `-m venv` over
    # this venv keeps site-packages. The override stays on this single package:
    # never set PIP_IGNORE_REQUIRES_PYTHON for the whole resolve.
    # Drop this block when misaki ships a release without the ceiling.
    system python, "-m", "venv", libexec
    system libexec/"bin/pip", "install", "--no-deps",
           "--ignore-requires-python", "misaki==0.9.4"
  end

  def install
    if Dir[buildpath/"omlx/*"].none?
      odie "dev-src checkout missing at #{self.class.dev_src} — run: omlx-uplift dev bootstrap"
    end
    # UP-51 closed 2026-10-29: this formula used to pin `preshed==3.0.13` through
    # PIP_CONSTRAINT, because preshed 3.0.14 made every spacy.load() die inside
    # Tokenizer._flush_specials (jundot/omlx#4831). PyPI YANKED 3.0.14 and 3.0.15
    # loads models fine — verified on this box's interpreter, 3.0.13/14/15 side by
    # side. No ceiling needed, upstream or here. Do not add one back.

    # Third trap out of upstream 3a5a6b2, and it only bites on macOS 27. mlx-audio
    # 0.6.3's `[all]` extras ask for `uvicorn[standard]`, which pulls the prebuilt
    # maturin wheel `watchfiles`. That .so has no room in its Mach-O header for
    # Homebrew's rewritten ID, so an otherwise COMPLETE build dies in the linker fixup
    # after the keg is installed:
    #   Failed changing dylib ID of .../site-packages/watchfiles/_rust_notify.abi3.so
    #   MachO::HeaderPadError ... needs to be relinked with -headerpad_max_install_names
    #   Error: Failed to fix install linkage
    # ...and brew exits 1 having printed its own success banner. The parent already
    # carries a --no-binary list for exactly this class of wheel, but that list lives
    # inside the inherited install body, and copying it here is the mistake that caused
    # trap (a). pip's format control is append-style, so the env adds one name without
    # forking anything: verified against this box's pip with a CLI --no-binary for a
    # different package present - watchfiles still resolves to the sdist, which builds
    # with the parent's own RUSTFLAGS/LDFLAGS headerpad. watchfiles is only uvicorn's
    # dev-reload watcher; nothing here imports it, so building it from source costs
    # Rust time and nothing else.
    # BUG-11 (2026-12-16): llguidance 1.10.1 is the same class — a maturin wheel
    # whose _lib.abi3.so has 48 bytes of header slack (1.9.1 had 12708) and brew's
    # rewritten LC_ID_DYLIB grows by 72, so the same HeaderPadError killed the build
    # (a user machine first, then the devbox). It rides in through mlx-vlm and has no pin; the
    # sdist builds with the same Rust toolchain watchfiles already needs. The list
    # holds maturin/Rust wheels without header padding — add the next one here.
    ENV["PIP_NO_BINARY"] = "watchfiles,llguidance"
    retarget_engine_python
    super
    ENV.delete("PIP_NO_BINARY")
    # The parent links bin/omlx; this keg must NOT, or linking both formulas
    # at once collides. Rename inside the keg (pre-link), leave the libexec
    # venv untouched.
    if (bin/"omlx").symlink? || (bin/"omlx").exist?
      File.rename(bin/"omlx", bin/"omlx-dev")
    end
    # BUG-11 guard: name every venv .so whose Mach-O header cannot hold
    # brew's rewritten LC_ID_DYLIB, BEFORE fix_dynamic_linkage fails on it.
    # Same arithmetic ruby-macho's replace_command uses: the new command
    # must fit in (low_fileoff - header - sizeofcmds), so the slack is
    # free = low_fileoff - header - sizeofcmds and the requirement is the
    # command GROWTH (new id size - old id size; brew rewrites the id to
    # the opt/ path). A wheel whose id is already long (pip wrote an
    # absolute path) needs no growth and passes at any slack; llguidance
    # 1.10.1 (id "@rpath/...", 48 bytes free, 72 needed) is the failure
    # this guard exists for.
    begin
      require "macho"
      opt_libexec = "#{HOMEBREW_PREFIX}/opt/#{name}/libexec"
      cmd_size = ->(s) { ((24 + s.bytesize + 7) / 8) * 8 }
      Dir[libexec/"lib/python*/site-packages/**/*.so"].each do |so|
        begin
          macho = MachO::MachOFile.new(so)
          next unless macho.dylib?
          old_id = macho.dylib_id.to_s
          rel = so.to_s.sub("#{libexec}/", "")
          required = cmd_size.call("#{opt_libexec}/#{rel}") -
                     cmd_size.call(old_id)
          # low_fileoff is private in ruby-macho; inline its arithmetic
          # (the minimum non-empty, non-zerofill section file offset).
          low = File.size(so)
          macho.segments.each do |seg|
            if seg.nsects.zero? && seg.fileoff.positive? &&
               seg.filesize.positive? && seg.fileoff < low
              low = seg.fileoff
            end
            seg.sections.each do |sect|
              next if sect.empty?
              next if sect.type?(:S_ZEROFILL)
              next if sect.type?(:S_THREAD_LOCAL_ZEROFILL)
              low = sect.offset if sect.offset < low
            end
          end
          free = low - macho.header.class.bytesize -
                 macho.header.sizeofcmds
          next unless required.positive? && free < required
          opoo "BUG-11 guard: #{File.basename(so)} has #{free} bytes of " \
               "Mach-O header slack but brew's dylib-ID rewrite needs " \
               "#{required} more - add the package to PIP_NO_BINARY"
        rescue StandardError
          next
        end
      end
    rescue LoadError
      # ruby-macho unavailable in this context - best-effort guard only
    end
  end

  def caveats
    port = OmlxDevConstants.dev_config["port"] || 8001
    base = OmlxDevConstants.dev_config["base_path"] || "~/.omlx-dev"
    <<~EOS
      omlx-dev builds from #{self.class.dev_src} (branch #{self.class.dev_branch}).
      Build/rebuild ONLY via:  omlx-uplift dev install

      Service (runs on port #{port}, data root #{base}):
        brew services stop omlx && brew services start omlx-dev
      Running BOTH services at once is usually unwanted (shared mutable state).
    EOS
  end

  test do
    assert_match version.to_s, shell_output("#{bin}/omlx-dev --version")
    system libexec/"bin/python", "-c",
           "import spacy; spacy.load('en_core_web_sm')"
    verify_custom_kernels(libexec/"bin/python") if build.with?("custom-kernel")
  end
end

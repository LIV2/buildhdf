# Configuration

buildhdf reads two kinds of YAML file:

- a **job file** (`buildhdf run -c JOB.yaml`) runs one Installer script against a set
  of volumes;
- a **build file** (`buildhdf build BUILD.yaml`) creates a hardfile (or writes a real
  disk) and runs several jobs on it in order.

This page explains both, then lists every key in the [reference](#reference).

- [Command line](#command-line)
- [File basics](#file-basics)
- [Job files](#job-files)
- [Build files](#build-files)
- [Packages from a URL](#packages-from-a-url)
- [Packages from the host](#packages-from-the-host)
- [Packages without an installer](#packages-without-an-installer)
- [Building onto a real disk](#building-onto-a-real-disk)
- [Recipe: AmigaOS 3.1](#recipe-amigaos-31)
- [Recipe: AmigaOS 3.2.3](#recipe-amigaos-323)
- [Reference](#reference)

## Command line

```sh
buildhdf questions SCRIPT                      # every question the script can ask, no system needed
    --image FILE.adf|.hdf|.iso [--part DH0]    #   read SCRIPT from inside an image
    --url URL [--icon PATH]                    #   download an LHA or zip archive and use its installer
    --language deutsch                         #   use that language's strings
    --yaml                                     #   print an answer: list with the defaults
buildhdf run -c JOB.yaml [SCRIPT]              # run (script from the job if omitted)
    --list-questions   print every question asked, with its default and the answer used
    --pretend          dry run: change nothing
    --log              print the full event log
    --strict           report undefined variables, bad formats, failed file operations
buildhdf build BUILD.yaml [--log]              # create a hardfile and run several jobs on it
    --no-cache         run every step, without the step cache
    --from-step N      run the steps from step N on again, even if they are cached
    --no-update-check  use downloads already in the download cache without asking for newer files
buildhdf cache [clean]                         # the step cache's size, or empty it
buildhdf check BUILD.yaml [--offline]          # what the build would do and what would stop it; writes nothing
buildhdf options BUILD.yaml [INCLUDE…] [--yaml]  # the options the build's includes offer
buildhdf includes [BUILD.yaml] [--paths]       # the include files a build can use, and what each is for
buildhdf parse SCRIPT                          # syntax check
buildhdf ls IMAGE [PATH...] [-l] [-R]          # the partitions, or the files at Amiga paths
buildhdf cat IMAGE PATH...                     # print files
buildhdf get IMAGE PATH [DEST] [-R]            # copy a file (or with -R a drawer) out
buildhdf diff A B [--text] [--dates]           # the files that differ between two images
buildhdf manifest IMAGE                        # the versions of the commands, libraries ...
buildhdf screenmodes IMAGE [--formats F]       # the screen modes screenmode: takes, with their IDs
```

`questions` reads the script without running it. It evaluates the constant strings
of the chosen language, then lists each ask function with its line, procedure,
prompt, choices and default. Parts only known at runtime are shown as `<name>`. It
lists everything the script *can* ask; a real run asks the questions on the path it
takes. `askdisk` entries show the volumes a job must provide. With `--yaml`, rules
whose default is computed at runtime are written commented out.

### Looking inside an image

`ls`, `cat`, `get`, `diff` and `manifest` read `.hdf`, `.adf` and `.iso` files, and
never change them. A path names the partition by its device name or its volume label,
as on the Amiga: `DH0:S/Startup-Sequence` and `Workbench:S/Startup-Sequence` are the
same file. A path without a colon is in the first partition. A hardfile
without an RDB is `DH0`, an ADF `DF0` and an ISO `CD0`.

```sh
buildhdf ls a1200.hdf                          # device, label, dostype, size and space used
buildhdf ls -l a1200.hdf DH0:Libs              # protection bits (hsparwed), size, date
buildhdf ls -R a1200.hdf Work:                 # everything on the Work partition
buildhdf cat a1200.hdf DH0:S/User-Startup
buildhdf get -R a1200.hdf DH0:Prefs/Env-Archive saved/   # saved/Env-Archive/...
buildhdf diff old.hdf new.hdf --text           # what a change to the build did
```

`diff` pairs the partitions by device name, then lists the files and drawers only
in the first image (`-`), only in the second (`+`), and those whose content, size,
protection bits or comment differ (`~`). Dates are left out, since every build
writes new ones, unless you give `--dates`. With `--text` it shows the changed lines
of text files such as `S:Startup-Sequence`. It exits with status 0 when the images
hold the same files and 1 when they don't.

`manifest` lists the version string (`$VER:`) of every program in `C`, `L`, `Libs`,
`Devs` and `Classes`, and of libraries, devices, handlers, datatypes and classes
elsewhere, with `(no $VER)` for one that has none.

A build writes a manifest of its own beside the image: `a1200.hdf` gets
`a1200.manifest.txt`. It lists, for each step, the files and drawers the step
added (`+`), changed (`~`) or deleted (`-`), with the skipped steps and the step
that stopped the build, and ends with the version list. A step that came from the
step cache shows the changes it made when it ran. `target: manifest: false`
leaves it out; `manifest: lists/a1200.txt` writes it there instead. For a real
disk it goes beside the build file (`disk4.manifest.txt`).

## File basics

Job and build files are YAML mappings (`.yaml`). Existing `.toml` files still load.
Versions must be quoted (`kickstart: "40.68"`): YAML would read `40.10` as the number
40.1.

Paths on the host are relative to the file that names them. In a build, a path that
starts with `{media}/` is looked for in the media folders instead (see
[Media](#media)). Amiga paths (`Vol:dir/file`) are resolved in the job's volumes.

## Job files

A job file lists the volumes (images or host directories), settings and the answers
for the script's questions. See `examples/os31.yaml` and `examples/mmulib.yaml`.

Volumes are mounted under their volume label, or `name:`. Give `device: DH0` for a
device name and `write: true` to allow changes. `RAM:`, `ENV:` and `T:` always exist.
`settings: sys: "Vol:"` assigns `SYS:`, plus `C:`, `S:`, `L:`, `LIBS:`, `DEVS:` and so on
wherever those drawers exist. `assigns:` adds more. As on a booted system, the
`Assign` lines of `S:User-Startup` are made too (`MUI:` from a MUI on the disk, `LIBS:`
with `ADD`), wherever their targets exist; they don't replace an assign already made
or hide a volume.

`settings: icon` (`@icon`, and with it the current directory) defaults to the
script's path plus `.info`. Set it when a script is started from another icon,
like the AmigaOS installers' `Install/English.info` or Picasso96's `Setup.info`.

Answers are matched against the questions the script asks, by a regex on the prompt
and, optionally, the ask function; the first matching entry wins. `buildhdf questions
SCRIPT --yaml` prints a complete `answer:` list with the defaults filled in, ready to
edit. See [`answer` entries](#answer-entries).

## Build files

`buildhdf build FILE.yaml` creates a partitioned hardfile (`target:`), or writes a
real disk such as a CF card (`target: disk:`, see
[Building onto a real disk](#building-onto-a-real-disk)), and runs several install jobs
on it in order (`step:`, inline or `job: file.yaml`), with one machine profile
(`system:`) for all of them. A build-level `volume:` list is mounted in every step,
e.g. `{host: ../downloads, name: Downloads}` for the downloaded packages; a step's own
volume with the same name or device replaces it.

Examples:

- `examples/a4000-32.yaml` installs AmigaOS 3.2 for an A4000/040 from the CD ISO, then
  MMULib, xSysInfo and Picasso96 (uaegfx), onto `Workbench` (DH0) and `Work` (DH1).
- `examples/a1200.yaml` puts an A1200 together from the include files that come
  with buildhdf: the machine comes from `machines/a1200`, its CPU from
  `boards/68060`, AmigaOS 3.2.3 (with MMULib's library for that CPU) from `os323`,
  and xSysInfo from `xsysinfo`. See
  [Sharing steps](#sharing-steps-with-include) and
  [Choosing by the machine](#choosing-by-the-machine).
- `examples/a4000-32-prism.yaml` is the same with PrismRTG instead of Picasso96.
  PrismRTG's own m68k setup tools (`PrismSetup`, `PrismPrefs`) run under vamos, and one
  `command:` rule supplies the card (`run: true` runs the real `DETECT` first, `env` then
  sets `PrismCard`). It also installs two packages without an installer: SnoopDos (a
  drawer for `Work:`) and just the `devtest` executable (into `SYS:C`).

Every step gets the target partitions as writable volumes, under their device names.
`settings: sys` defaults to the first partition. An assign a step makes into them
(an installer's `makeassign`, or `Assign` it runs) is still there in the later steps,
as it would be on the Amiga until it restarts: Zune68's installer assigns `MUI:`, and
IBrowse's, a step later, copies its classes there.

### Rebuilding: the step cache

buildhdf keeps the image as it is after each step, in `~/.cache/buildhdf/steps`. When
you build again, the steps that haven't changed are not run: the image is restored
from the last of them, and only the steps after it run. Adding a package at the end
of a build that installs AmigaOS takes the time the package takes.

A step runs again when anything it depends on changes, and so does every step after
it:

- the step itself: its settings, answers and actions, or its job file;
- the machine (`system:`), or an option the step uses (a placeholder or a `when:`
  key in it; other options don't count);
- a file it reads: a local archive, image, ISO or script by its size and date, and
  a `host:` folder by its files' sizes and dates;
- a download, when the server has a newer file (see
  [Packages from a URL](#packages-from-a-url));
- the target's layout (size, partitions, RDB drivers), or buildhdf itself.

A build that stops at a failed step starts from that step next time. `--from-step N`
runs the steps from N on again anyway, for example after changing something buildhdf
doesn't see, such as a program on a server that doesn't say when its file changed;
`--no-cache` runs every step and keeps nothing. `--no-update-check` doesn't ask the
servers whether a download has a newer file: what is in the download cache is used as
it is, so the steps that haven't changed come from the step cache without waiting for
the network (a download not in the cache yet is still fetched).

Images are copied as clones on file systems that can (APFS on macOS, Btrfs or XFS on
Linux), so a copy takes almost no space until it changes; elsewhere they are copied
sparsely. The cache holds the last run of each build file, and drops the builds used
longest ago while it is larger than 20 GiB (`BUILDHDF_STEP_CACHE_MAX=50Gi` to change
that). `buildhdf cache` shows what it holds, and `buildhdf cache clean` empties it.

The step cache is not used for a real disk (`target: disk:`), nor with `target:
create: false`, where the steps install onto what is already there: every step runs.

### Base disks

A step can also be a **base**: an existing disk copied onto the new target without
being written to. Its files keep their protection bits, dates and comments; later
steps install on top of it, and a later base overwrites files of an earlier one. This
starts a new disk from an installed system, here a 3.2.2 hardfile, then adds a package:

```yaml
target:
  image: new.hdf
  size: 200Mi
  overwrite: true
  partition:
    - {name: DH0, label: Workbench, size: 100Mi, bootable: true}
    - {name: DH1, label: Work, size: rest}
step:
  - name: Base 3.2.2
    base: {image: media/workbench-322.hdf}    # its DH0 goes to the new DH0
  - url: http://au.aminet.net/disk/misc/devtest.lha
    actions:
      - {copy: "devtest_#?/devtest", to: "SYS:C"}
```

The target partitions keep their own labels. File system drivers in the source's RDB
are not copied; list them in `target: filesystem:` (which can read them from the same
image with `image`, `part` and `path`). See [`step` entries](#step-entries) for all of
`base:`'s options.

### Sharing steps with `include:`

A step `include: file.yaml` (or a list of files) is replaced by that file's steps, so
several builds can share them. The included file has a `step:` list and perhaps a
`system:` and `options:` (below), and can include others. Paths in its steps (`host:`, `job:`,
`base:` images, volumes) are relative to the included file, so it works from builds
in any folder.

buildhdf comes with include files for AmigaOS, MMULib, the TCP/IP stacks, RTG, MUI,
IBrowse and more; `buildhdf includes` lists them, with what each is for. A build
names one without a path: `include: os323` (`.yaml` may be left out). An include is
looked for, in order, in:

1. the folder of the file that includes it,
2. the build file's folder,
3. each folder of `BUILDHDF_INCLUDE_PATH` (separated by `:`),
4. `~/.config/buildhdf/include` (`$XDG_CONFIG_HOME/buildhdf/include`),
5. the includes that come with buildhdf.

So a file of your own beside the build, `xsysinfo.yaml`, replaces the built-in one
of that name; a build or job file of the same name is passed over. The built-in
includes find each other in their own folder first, so a file of yours replaces one
the build names, not one they include. With `include: common/apps.yaml`, the same
search looks for `common/apps.yaml` in each folder:

```yaml
# common/apps.yaml
step:
  - url: http://au.aminet.net/util/libs/MMULib.lha
  - host: files                       # common/files
    to: "Work:Files"

# a4000.yaml
step:
  - name: AmigaOS 3.2
    ...
  - include: common/apps.yaml
  - url: http://au.aminet.net/util/moni/SnoopDos.lha
    to: "Work:SnoopDos"
```

So a build can be put together like this, each file pulling in what it needs:

```yaml
# a1200.yaml: the disk and the machine
target: {image: a1200.hdf, size: 2Gi, partition: [...]}
system: {kickstart: "47.96", model: A1200}
step:
  - include: boards/tf1260.yaml     # the CPU, and the board's tools
  - include: os323                  # built in
  - include: apps/xsysinfo.yaml

# boards/tf1260.yaml
system: {cpu: 68060, fpu: "68060"}
step:
  - url: ...                        # the board's tools
  - include: ../apps/mmu060.yaml
```

An included file's `system:` adds to the build's. The machine is described once:
a key the build or another include sets to a different value is an error (`cpu:
68040` in the build and `cpu: 68060` in the board's file); the same value, also
written differently (`68060` and `"68060"`), is fine. Its `rom:` is relative to the
included file.

An included file's `options:` are defaults the build can change (see
[Options](#options)).

The built-in includes find the OS media in the media folders, below.

An include step can have a `when:` (see
[Choosing by the machine](#choosing-by-the-machine)): its steps, and those of the
files it includes, then run only on a machine it matches. A file with a `system:`
can't be included that way, since the machine would then depend on itself.

### Machines and boards

A build starts with its machine's file, then a file for each board that changes
the machine, then the OS:

```yaml
system: {kickstart: "47.96"}
step:
  - include: machines/a1200         # model: A1200, chiprev: AGA, the CD drive
  - include: boards/68060           # cpu: 68060 and its FPU
  - include: os323
```

| File | Machine |
|---|---|
| `machines/a500`, `machines/a2000` | `model`, `chiprev: OCS`. No hard disk or CD controller: the build names the controller's device and unit. For the ECS chips, copy the file beside the build and change `chiprev`. |
| `machines/a600` | `model: A600`, `chiprev: ECS`; a CD drive is the IDE slave, `scsi.device` unit 1. |
| `machines/a1200`, `machines/a4000` | `model`, `chiprev: AGA`; a CD drive is the IDE slave, `scsi.device` unit 1. |
| `machines/a3000` | `model: A3000`, `chiprev: ECS`; a CD drive is SCSI ID 2 on `scsi.device`. The OS includes then install the A3000's tools (see [Recipe: an Amiga 3000](#recipe-an-amiga-3000)). |
| `boards/68060` | A 68060 accelerator: `cpu: 68060` and its FPU. A file for one board can include it and add the board's tools. |
| `boards/bfg9060` | Matthias Heinrichs's BFG9060, a 68060 card for the A3000 and A4000: `boards/68060`, so the OS gets MMULib's `68060.library`. Include it after the OS. `bfg9060-sensors: true` adds Sensei (see [Recipe: sensors](#recipe-sensors-sensei)) with the card's temperature and voltage sensor, read over I2C (`sensei-i2c`); `bfg9060-flash-cache: true` adds a line to `ENVARC:MMU-Configuration` that caches the card's flash, for Kickstart modules in it; `bfg9060-flashtool: true` puts FlashBFGCLI, which writes the flash, into `C:`. The board's fast RAM stays in use beside the card's 128 MB: count both in `total-mem`. |
| `boards/zz9000` | The MNT ZZ9000's drivers (see [Recipe: graphics cards](#recipe-graphics-cards)). |
| `boards/kicksmash` | Kicksmash's AmigaOS programs from its GitHub release (Chris Hooper's Kickstart ROM replacement with flash banks, a USB link to a host and a ROM switcher): `smash`, `smashftp`, `smashfs` and `smashnet` into `C:` (`kicksmash-commands`), SmashTool and the ROM images it writes into a bank (`switcher.rom`, `smashfsrom`) into a `Kicksmash` drawer in `kicksmash-drawer` (`SYS:Tools/`), and `smashnet.device` into `DEVS:Networks`: with `network: smashnet` and `network-device: smashnet.device` a TCP/IP stack uses it, over `hostsmash -n` on the host. `kicksmash-smashfs: true` starts `smashfs` at boot, so the volumes `hostsmash` exports appear. |
| `boards/daynaport` | The DaynaPORT Wi-Fi network of a BlueSCSI V2 or ZuluSCSI (see [Recipe: networking](#recipe-networking)). |

A machine's file gives `model` and `chiprev` in its `system:`, and the machine's
facts that includes use, such as where a CD drive is (`cd-device`, `cd-unit`), as
options. The build's options change those; they also win over the defaults of the
includes deeper down (`cd.yaml`, which `odfilesystem.yaml` includes), because the
build includes the machine's file itself. The CPU, FPU and Kickstart vary from one
machine to the next, so they are the build's, or a board's file's.

The OS includes (`os31`, `os314`, `os323`) end with `machines/tools`: the tools for
the build's model, such as the A3000's, which so land in the new `C:` after the OS,
whatever order the build names its files in.

### Media

The OS media, the CD image, the floppy images and the archives you bought, are named
`{media}/` and a path: `iso: "{media}/AmigaOS3.2CD.iso"`. That works as the whole of
a `url:`, `host:`, `iso:`, `image:`, a `target: filesystem:` `file:` or `image:`, a
`system: rom:`, and a path option the build sets (`ibrowse-key: "{media}/IBrowse3Key"`).
Quote it: YAML reads a value that starts with `{` as a mapping. The rest of the path is
looked for, in order, in:

1. the build's `media:`, a folder or a list of folders, relative to the build file,
2. each folder of `BUILDHDF_MEDIA` (separated by `:`),
3. `media/` beside the build file,
4. `~/.local/share/buildhdf/media` (`$XDG_DATA_HOME/buildhdf/media`).

The AmigaOS 3.1 floppies, the 3.2 CD and the 3.2.3 update are also recognised by
their contents: when no folder has `AmigaOS3.2CD.iso`, a file anywhere in the media
folders (or the folders below them) with that CD's contents is taken, whatever it is
called. Only files of the right size are read, and each is read once: the checksums
are kept in `~/.cache/buildhdf/media-sha1.json`. A copy that differs, such as a
floppy image that was written to, is found by its name only.

A file in none of them stops the step with the list of folders searched. So keep your
media in one place and point every build at it:

```yaml
media: ~/Amiga/media                # AmigaOS3.2CD.iso, AmigaOS-3.2.3.lha, adf/...
```

The examples in this repository use `media: ../media`, the `media/` folder at its top.
`media` can't be the name of an option.

### Choosing by the machine

The build's `system:` (with what included files add) decides what is installed.
Installer scripts see it already: `(database "cpu")`, `C:CPU`, MMULib's `TestCPU`
and so on. The build and job files can choose by it too, in three ways.

**`when:`** on a step, an include, an answer, an action, a volume or a command rule
keeps it only on a machine it matches; on any other, a step is skipped (shown as
`skipped` in the build output) and the other entries are left out:

```yaml
step:
  - url: http://aminet.net/util/libs/MMULib.lha
    when: {cpu: ">=68020"}
    answer:
      - {prompt: Install the FPU emulation, value: true, when: {fpu: false}}
  - include: rtg
    when: {model: [A3000, A4000]}
  - actions:
      - {copy: Tools/Fast, to: "C:", when: {cpu: ">=68040", kickstart: ">=47"}}
```

`when:` is a mapping, and every key in it must hold:

| Key | Compared |
|---|---|
| `cpu` | In CPU order: 68000 < 68010 < 68020 < 68030 < 68040 < 68060 < 68080. `68040`, `"040"` and `68LC040` are all the 68040. |
| `fpu` | `true` (has one) or `false` (`NOFPU`), or as text: `FPU40`, `68882`. |
| `mmu` | `true` (has one) or `false`. |
| `kickstart` | As versions: `">=47"` holds for 47.96 and 47.111; `"47"` matches every 47.x. With `rom:`, the ROM's version. |
| `model`, `chiprev`, `os` | As text, ignoring case. |
| `vblank`, `total-mem`, `graphics-mem` | As numbers. |
| `not` | A mapping that must not hold: `not: {model: A4000}`. |
| `any` | A list of mappings, one of which must hold: `any: [{cpu: 68060}, {model: A4000}]`. |

A value is exact (`cpu: 68040`), a comparison (`">=68040"`, `"<68020"`, `"!=68060"`;
`>`, `<=` and `=` too, for CPUs, versions and numbers), or a list of values, any
of which may match (`cpu: [68040, 68060]`). A key the system doesn't set has the
default the script sees (see [`system`](#system)): `cpu` 68020, `fpu` `NOFPU`,
`model` A1200, `kickstart` 40.68; `mmu` is the CPU's (see [`system`](#system)).

**Placeholders** in any text of a step or job: `{cpu}` (`68060`), `{cpu-short}`
(`060`), `{fpu}`, `{model}`, `{kickstart}`, `{chiprev}` and `{vblank}` become the
machine's values, so a package's files for each CPU can be named:

```yaml
actions:
  - {copy: "bin/tool.{cpu-short}", to: "C:", newname: tool}
answer:
  - {prompt: Which processor, value: ["{cpu}"]}
```

**A choice by CPU**: a mapping whose keys are all CPUs (and perhaps `default`)
becomes the value for the fastest CPU in it that is not faster than the machine's;
`default` covers slower ones. It works for any value: a `copy:` path, an answer, a
`url:`. With nothing for the CPU and no `default`, the step fails.

```yaml
actions:
  # a 68060 or 68080 gets tool.060, a 68040 tool.040, a 68020/68030 tool.020,
  # a 68000/68010 tool.000
  - copy: {68060: bin/tool.060, 68040: bin/tool.040, 68020: bin/tool.020, default: bin/tool.000}
    to: "C:"
    newname: tool
answer:
  - prompt: Replace which processor          # MMULib, in mmulib.yaml
    value: {68060: ['68060'], 68040: ['68040'], 68030: ['68030'], 68020: ['68020']}
```

All three work in a job file run on its own (`buildhdf run`) too, with that job's
`system:`. `system:` itself is never changed by them. Mistakes in a step's `when:`
(an unknown key, a CPU that doesn't exist) are reported before the build writes
anything.

### Options

`options:` are choices of your own that `when:` and placeholders can use like
`system:` keys. An included file offers them with defaults, and the build file
changes them; `os323.yaml` has two:

```yaml
# os323.yaml
options:
  glowicons: {default: true, help: "true: GlowIcons; false: the standard icons"}
  mmulib: {default: true, help: "true: the latest MMULib from Aminet; false: none"}
step:
  - name: AmigaOS 3.2
    answer:
      - {function: askbool, prompt: install GlowIcons, value: "{glowicons}"}
    ...
  - include: mmulib.yaml
    when: {mmulib: true}

# a1200.yaml
options:
  glowicons: false        # the standard icons
  mmulib: false           # no MMULib
step:
  - include: os323
```

- A value is `true`/`false`, a number, text, or a list of those. A name is lower
  case (letters, digits, `-`, `_`) and not a `system:` key (`cpu`, `model`, …).
- An included file declares each option as `{default: …, choices: […], help: …}`;
  a plain value (`glowicons: true`) is a default with nothing else said.
  `choices` lists the values allowed (`wbdock2-style: {default: classic, choices:
  [classic, funny, lcars, spellarium, none], …}`); an option that takes any text, a
  drawer or a path, has none, and one whose default is `true` or `false` allows just
  those. A value an include doesn't allow stops the build before anything is
  written, with the include's name and the values it allows. `help` says what the
  option is for: `buildhdf options` shows it.
- `when: {glowicons: true}` compares as text, ignoring case (`true` is `"true"`);
  numbers also with `>=`, `>`, `<=`, `<`. A list option matches when one of its
  values does.
- A string that is just one placeholder, `"{glowicons}"`, becomes the option's value
  as it is: `false`, not the text `"false"`, as an askbool answer wants. Inside other
  text it is text: `"glow={glowicons}"` is `glow=false`.
- The build's `options:` win. Of the included files, the one nearer the build wins:
  `os323.yaml`'s default wins over one in the `mmulib.yaml` it includes. Two files
  at the same depth with different defaults are an error, which an entry in the
  build's `options:` settles.
- A file included with a `when:` still gives its defaults.
- A path in the build's options is relative to the build file. That holds when an
  include uses it as the whole of a `url:`, `host:`, `iso:` or `image:`
  (`url: "{picasso96}"` with `picasso96: media/Picasso96-3.6.2.lha`), although the
  include's own paths start at the include's folder.
- An option in the build that no step uses and no included file offers gets a
  warning, since it is most likely misspelt (`glowicon`).

A job file can have `options:` too, for `buildhdf run`; in a build, the build's
options win over a step's own.

`buildhdf options BUILD.yaml` lists every option the build's includes offer: its
value, the files that offer it, its help and its choices. Include names after the
build, or without one, add theirs (`buildhdf options os323 ibrowse`). With `--yaml`
it prints them as the build's `options:` block, the build's own values set and the
others commented out with their defaults; `examples/a1200.yaml`'s block is made that
way.

### Checking a build

`buildhdf check BUILD.yaml` reports what the build would do, and what would stop
it, without writing anything:

- the machine, as the steps see it;
- each step, whether it runs or is skipped, and the `when:` that skips it;
- `fail:` steps that would stop the build (an include's check of its options);
- option values an include doesn't allow, and options no step uses;
- media (`{media}/…`) and host files that aren't there;
- URLs that don't answer. With `--offline` it doesn't try them, and lists the ones
  not in the download cache, which the build would need the network for.

It exits with 1 when it finds a problem, so a script can run it before a long build.

### File systems

Partitions can use other file systems. `dostype: PDS3` (or `PFS3`) gives a PFS3
partition, formatted with `pfs3` by default, and `target: filesystem:` puts the driver in
the RDB so Kickstart can mount it at boot. The driver comes from a host `file`, or from an
`image` at `path`, e.g. `L/pfs3aio` on an AmigaOS 3.2.2 hardfile. buildhdf and vamos read
and write PFS3 through amitools; FFS and OFS (`DOS0`–`DOS7`) work as before.

## Packages from a URL

A volume can be an LHA or zip archive's URL: `{url: http://aminet.net/util/libs/MMULib.lha}`,
or an archive on your computer: `{url: ../media/AmigaOS-3.2.3.lha}` (relative to the
file that names it; not copied to the cache). A single Amiga program (a hunk file,
such as the bare executable some GitHub releases have) works too: the volume then
holds just it, under its name (`…/release_1.1/sdmac` gives `sdmac:sdmac`).
buildhdf downloads it into `~/.cache/buildhdf/downloads`, checks that
it really is an LHA or zip archive or a program (not an error page), extracts it into a temporary
directory, and mounts it read-only under the archive's name (`Package.zip` becomes
`Package:`). Optional: `sha256:`,
`cache: false` (download it every time), `name:`.

Each build takes the latest release: the first time a build uses a URL, buildhdf asks
the server whether its file is newer than the cached copy (with the ETag and
Last-Modified date it was sent with), and downloads it again only if it is. A server
that sends neither has the file downloaded again each build. When the server can't be
reached, or sends an error page, the cached copy is used, with a warning. With the
[step cache](#rebuilding-the-step-cache), a build asks about all the downloads its
steps use before the first step, eight at a time, so a rebuild whose steps haven't
changed doesn't wait for one server after another. `buildhdf build --no-update-check`
doesn't ask at all, and uses the cached copies as they are.

Without `settings: script`, the archive's installer is found from its icons: the
shallowest `.info` whose default tool is `Installer`, its `SCRIPT=` tooltype, and its
`APPNAME`, `MINUSER` and `DEFUSER` tooltypes for `app-name` and `user-level`. In a
build, a step can therefore be just a URL (`sys:` defaults to the first target
partition):

```yaml
step:
  - url: http://au.aminet.net/util/libs/MMULib.lha
  - url: http://au.aminet.net/util/moni/xSysInfo.lha
```

To use another installer in the archive, name its icon, as a path inside the archive
(`.info` optional). That icon's `SCRIPT=` and tooltypes are used instead:

```yaml
  - url: http://au.aminet.net/driver/video/Picasso96.lha
    icon: Picasso96Install/Drivers/ADPro/Install_English.info
```

A volume entry takes the same `icon:` (`{url: …, icon: …}`). An Amiga path in
`settings: icon` also selects the installer.

A job file can say `url:` at the top level the same way, and
`buildhdf questions --url URL [--icon PATH]` lists an archive's questions straight
from the web.

### LHA extraction

Extraction uses Lhasa (`apt install lhasa`). Lhasa stops, without an error, at an
archive header that has no file name. Picasso96.lha has two, and Lhasa then loses 18
files, its `Setup.info` among them. On macOS, `lha` (LHa for UNIX) reads the
archive's Latin-1 names as Japanese: `Catalogs/español` arrives misspelled and
`Catalogs/türkçe` fails to extract. buildhdf looks for every name in the archive's
headers in what was extracted, and when one is missing or `lha` failed it uses the
Python `lhafile` package instead (`pip install -e '.[lha]'`), or stops with an error
if that isn't installed. On macOS, install `lhafile`.

### Zip extraction

Zip archives are told apart from LHA by their contents, not their names, and are
extracted with Python's own `zipfile`, so nothing needs to be installed. Names
without the zip's UTF-8 flag are read as UTF-8 when they are valid UTF-8, as
CP437 when an MS-DOS or Windows program made the zip, and otherwise as Latin-1,
which Amiga zip programs write. Files keep their dates, but not Amiga protection bits
or comments. macOS's `__MACOSX` drawer and `.DS_Store` files are left out.
Python can't extract the oldest compression methods (shrink, implode) or Deflate64,
and buildhdf stops with an error that names the file.

## Packages from the host

`host:` is `url:` for files on your computer: a folder (or a single file) becomes the
step's package, read-only, under the folder's name. It works with everything a `url:`
package does: an installer in the folder runs (an already extracted archive, such as
`downloads/xsysinfo`), and `to:`/`actions:` copy from it. Paths are relative to the
build file.

```yaml
step:
  - host: ../downloads/xsysinfo            # an extracted package: its installer runs
  - host: my-files                         # my-files/Tools/... -> Work:Mine/Tools/...
    to: "Work:Mine"
  - host: my-files/User-Startup            # one file
    actions:
      - {copy: User-Startup, to: "S:"}
```

The host doesn't store Amiga protection bits or comments, so copied files are
`----rwed` with no comment; use `protect:` actions where it matters (e.g. `+s` for a
script). To copy a whole host tree onto a partition as-is, a `base:` step with
`host:` does that.

## Packages without an installer

`to:` and `actions:` install a package that has no Installer script. buildhdf writes
an Installer script for them and runs it, so logging, `--pretend`, protection bits and
icons work as for scripted installs. When given, they replace the archive's own
installer.

`to:` is the drawer shortcut. An archive holding only drawers has them copied there
with their icons, as with a Workbench drag (`to: "Work:"` gives `Work:SomeTool`); a
drawer without an icon gets a default one. A flat archive (a program or other files at
the top level, perhaps next to drawers like `Catalogs`) has everything copied into
`to:`, so give it a drawer, which is created with an icon. Copying a flat archive into a
volume root (`to: "Work:"`) works but scatters its files, and the build prints a
warning:

```yaml
  - url: http://au.aminet.net/util/moni/SnoopDos.lha
    to: "Work:SnoopDos"
  - url: https://github.com/ChuckyGang/AmiPart/releases/download/v1.0-rc1-20261129-61f591d/AmiPart-1.0-RC1-20261129.lha
    to: "Work:AmiPart"      # AmiPart, its docs, Catalogs/ and support/
```

Missing drawers in `to:` are created, one level at a time, each with a drawer icon so
Workbench shows it. Drawers below system assigns (`LIBS:`, `C:`, `DEVS:`…) get none, and
`icons: false` on a `copy` turns them off. A missing volume is an error.

`actions:` is a list of steps, run after `to:` if both are given. Paths are inside the
archive unless they are Amiga paths (`Work:x`, `LIBS:`). All actions are listed under
[`actions` entries](#actions-entries):

```yaml
  - url: http://aminet.net/util/wb/SomeTool.lha
    to: "Work:"
    actions:
      - {copy: SomeTool/Libs/some.library, to: "LIBS:", version-check: true}   # like copylib
      - {copy: "SomeTool/Fonts/#?", to: "FONTS:"}            # a pattern
      - {copy: SomeTool/Extras, to: "Work:SomeTool", contents: true}
      - {assign: SomeTool, path: "Work:SomeTool"}            # Assign line in S:User-Startup
      - {startup: SomeTool, lines: ["SomeTool >NIL: QUIET"]}
      - {tooltype: "Work:SomeTool/SomeTool.info", set: {PUBSCREEN: Workbench}, stack: 16384}
      - {protect: "Work:SomeTool/SomeTool", flags: "+e"}
      - {makedir: "Work:SomeTool/Data", icon: true}
      - {delete: "Work:SomeTool/Old", all: true}
      - {textfile: "ENVARC:SomeTool.prefs", text: "MODE=1\n"}
      - {insert: "SomeTool >NIL:", into: "S:Startup-Sequence", before: "IPrefs"}
      - {replace: "^C:SetPatch", in: "S:Startup-Sequence", with: "C:SetPatch QUIET SKIPROMUPDATES"}
      - {run: 'C:SetPatch QUIET'}                            # any AmigaDOS command
      - {unsnapshot: "Work:", all: true}                     # let Workbench place the icons
```

To take just some files, copy them by path: `{copy: devtest_#?/devtest, to: "SYS:C"}`
installs only devtest's executable. Wildcards in drawer names are matched against the
archive when the job starts, and must match exactly one drawer; a pattern in the last
component copies every match.

A `copy` of a drawer lands inside `to:` with its icon (`contents: true` copies what's
in it instead), and `newname:` renames. The package is the step's `url:` archive, or
any volume named with `from:`.

### Tidying icons

Icons from archives keep the positions their authors snapshotted, so several
packages in one drawer can overlap. `unsnapshot:` clears the positions, as Workbench's
*Unsnapshot* does, and Workbench then lays the icons out without overlaps. Use it in a
last step to tidy everything the build installed:

```yaml
  - name: Tidy icons
    actions:
      - {unsnapshot: "Work:", all: true}
```

## Building onto a real disk

`disk:` builds straight onto an SD or CF card in a reader, or a USB disk, in place
of `image:`. Everything else works the same, Installer programs run by vamos
included.

```yaml
target:
  disk: /dev/disk4          # diskutil list (macOS) or lsblk (Linux) shows it
  overwrite: true           # needed: the disk is erased
  partition:
    - {name: DH0, label: System, size: 500Mi, bootable: true}
    - {name: DH1, label: Work, size: rest}
```

The whole disk is used, so `size:` is left out. The [step
cache](#rebuilding-the-step-cache) is not used: every step runs. With `create: true` (the default)
the old contents are erased: the first and last MiB are zeroed (an old PC partition
table and its backup copy at the end of the disk), and a new RDB and partitions are
written. With `create: false` the steps install onto the disk's existing
partitions; list them under `partition:` (`name` and `label`) as for an image.

Before anything is written, buildhdf refuses a disk that:

* is not a whole disk (a partition such as `/dev/disk4s1` or `/dev/sdb1`, a file);
* has anything on it mounted or in use. On macOS that includes APFS volumes
  stored on it; on Linux, swap, LVM, RAID and dm-crypt. Unmount it first
  (`diskutil unmountDisk disk4`);
* on macOS, is an internal fixed disk (the boot disk is one; a built-in card slot
  is removable and allowed);
* has sectors other than 512 bytes.

Writing a disk needs permission. Run buildhdf with `sudo`, or on macOS give
yourself the disk until it is ejected (`sudo chown $USER /dev/rdisk4`); on Linux,
join the `disk` group. On macOS `/dev/diskN` is written through `/dev/rdiskN`, the
much faster raw device. When the build ends, buildhdf flushes the disk and prints
how to eject it (`diskutil eject disk4`, or `sync; eject /dev/sdb`).

## Recipe: AmigaOS 3.1

`os31.yaml` installs AmigaOS 3.1 on a new disk from the six floppies
in `adf/` in a [media folder](#media) (`amiga-os-310-install.adf`, `-workbench`, `-extras`, `-locale`, `-fonts`
and `-storage`). Make it the build's first step, and describe a 3.1 machine in the
build's `system:`:

```yaml
system:
  kickstart: "40.68"            # or rom: a 3.1 Kickstart image
  model: A1200
step:
  - include: os31
  - url: http://au.aminet.net/util/moni/SnoopDos.lha
    to: "Work:SnoopDos"
```

3.1 is installed in English with no printer drivers and no extra keymaps; for other
choices, copy the include and change its `answer:` and `keymaps:`.

## Recipe: AmigaOS 3.2.3

`os323.yaml` installs AmigaOS on a new disk: 3.2 from
`AmigaOS3.2CD.iso`, then the 3.2.3 update from Hyperion's
`AmigaOS-3.2.3.lha`, both from a [media folder](#media), then the latest MMULib from Aminet
(`mmulib.yaml`; the CD's MMULibs 46.21 is much older) with the processor
library for the build's CPU (on a 68020 or later; see
[Choosing by the machine](#choosing-by-the-machine)). The CD's own MMULibs is never
installed: only the installer's separate "Install CPU Support Libraries" choice does
that, and the 3.2.3 update has none. Two [options](#options) change the install:
`glowicons: false` (the standard icons) and `mmulib: false` (no MMULib).
MMULib's MuFastRom and MuFastZero, which need an MMU, are started at boot only on a
machine with one: `system: mmu: false` says a 68030, 68040 or 68060 has none.
Make it the build's first step, as `examples/a4000-32.yaml` does:

```yaml
step:
  - include: os323
  - url: http://au.aminet.net/util/moni/xSysInfo.lha
  ...
```

The build's `system:` describes the machine. 3.2 is installed in English with no
extra keymaps; for other choices, copy the include and change its first step's
`answer:` and `keymaps:`.

The update runs from `Update3.2.3.adf` mounted as `DA0:`, as when you double-click
it on the Amiga. Its script reads `DAControl INFO` to find the ADF's drawer and loads
the Classes, DiskDoctor, Extras, Locale and Modules ADFs from there itself. Whether
it installs the 3.2.3 Kickstart modules depends on the ROM (`system: kickstart:` or
`rom:`, see [`system`](#system)), and the Modules ADF on `system: model:`.

## Recipe: networking

Three TCP/IP stacks have includes, and all three set up the network adapter the
build names in its [options](#options):

```yaml
options:
  network: genet                  # the Raspberry Pi's Ethernet on a PiStorm with Emu68
  network-address: dhcp           # or a fixed address, with these:
  # network-address: 192.168.1.20
  # network-netmask: 255.255.255.0
  # network-gateway: 192.168.1.1
  # network-dns: 192.168.1.1
step:
  - include: os323
  - include: roadshow                # or amitcp-ng, or aminetxduo
  - include: whdload
```

| Include | The stack |
|---|---|
| `roadshow.yaml` | Roadshow 1.15, the commercial stack, from `Roadshow.lha` in a [media folder](#media) (the archive as sold: it holds `Roadshow-1.15.lha`), or with `roadshow: demo` from `Roadshow-Demo-1.15.lha`. The 68020 build of `bsdsocket.library` on a 68020 or later. |
| `amitcp-ng.yaml` | AmiTCP_NG 4.1.8 from its GitHub release, an open-source stack that reads Roadshow's configuration files. |
| `aminetxduo.yaml` | AmiNetXDuo, the latest from Aminet: an open-source IPv4 and IPv6 stack with its own drivers for the Raspberry Pi. Its installer's questions are answered from the options; `aminetxduo-stack` (`auto`, `everything`, `minimal`, `micro`, `fat`) picks its build, by default from `system: total-mem` and the CPU as its installer would, and `aminetxduo-web: true` turns on its web server (every volume, a Shell and the screen, with no password). It needs an adapter. |
| `whdload.yaml` | Not a stack: WHDLoad, the latest from whdload.de, into `C:`. |

`network:` is one of `genet` and `wifipi` (a Raspberry Pi on a PiStorm with Emu68),
`a2065`, `ariadne`, `ariadne2`, `xsurf`, `zz9000`, `cnet` (an NE2000-compatible
PCMCIA card), `daynaport` (the Wi-Fi of a BlueSCSI V2 or ZuluSCSI, with
`boards/daynaport`), `uaenet` (an emulator's network) or `none` (the default: the stack is
installed and nothing is set up). Any other name needs its SANA-II driver as
`network-device: plipbox.device`; `network-unit` gives the unit. For Roadshow and
AmiTCP_NG the includes write `DEVS:NetInterfaces/<network>` (and for a fixed
address, the gateway and name server where each stack reads them), and the
network starts at boot unless `network-boot: false`. `network.yaml` lists
the adapters and their drivers.

The adapter's driver itself comes with the card, Emu68 or the emulator, not with
Roadshow or AmiTCP_NG: copy it to `DEVS:Networks` in a step of the build's own.
`boards/zz9000` and `boards/daynaport` install theirs. Wi-Fi also needs the
network's name and password, which only `boards/daynaport` sets up.

`boards/daynaport` installs Rob Smith's `scsidayna.device` 1.3 from Aminet, the
driver for the DaynaPORT Wi-Fi network that a BlueSCSI V2 (with a Pico W) or a
ZuluSCSI with Wi-Fi offers on the SCSI bus (a blank `NE4.hda` on its SD card turns
it on), and writes its settings, `ENVARC:scsidayna.prefs`:

```yaml
options:
  network: daynaport
  daynaport-scsi-device: scsi.device   # the SCSI controller's driver (HDToolBox shows it)
  daynaport-mode: 1                    # 1: scsi.device (A590, A2091); 2: gvpscsi.device; 0: others
  daynaport-ssid: MyNetwork            # join this Wi-Fi network at start ("": the board's own setting)
  daynaport-key: secret
step:
  - include: os323
  - include: boards/daynaport
  - include: roadshow
```

`daynaport-scsi-id` is the DaynaPORT's SCSI ID (`-1`, the default, finds it), and
`daynaport-priority` the driver's task priority. The Wi-Fi password is kept as text
in `ENVARC:scsidayna.prefs`.

## Recipe: SSH

`bebbossh.yaml` installs BebboSSH, the latest from Aminet. It puts the SSH client
`bebbossh`, `bebboscp`, the server `bebbosshd` (with SFTP) and `bebbosshkeygen` into
`C:`, and the build of `libbebbocrypt.library` for the CPU into `LIBS:`. It works on a
68000 and needs a TCP/IP stack, so include one before it:

```yaml
options:
  bebbossh-keys: "ssh-ed25519 AAAA... me@laptop"   # as in ~/.ssh/id_ed25519.pub
step:
  - include: os323
  - include: roadshow
  - include: bebbossh
```

The server starts at boot, from `S:User-Startup` after the stack's own section,
unless `bebbossh-server: false`. Its settings go into `ENVARC:ssh`, with the port from
`bebbossh-port` (22). The host key is made on the Amiga at its first boot, so two
Amigas built from the same file don't share one. Logins:
- `bebbossh-keys` are the public keys that may log in, one per line, in
  `ENVARC:.ssh/authorized_keys`. BebboSSH knows only Ed25519 keys.
- `bebbossh-password` is the password for `bebbossh-user` (`amiga`). It is written as
  is, and bebbosshd replaces it with a salted hash at the first login. bebbosshd
  1.53 doesn't answer a password login from OpenSSH, though, so use a key.

Without either the build stops: nobody could log in.

## Recipe: remote desktop and AI agent (Amigent)

`amigent.yaml` puts the Amiga half of [Amigent](https://github.com/akustikrausch/amigent),
the latest from Aminet, into `Work:` as the drawer `Amigent`: `amigentd` (and
`amigentd.000` for a 68000), the status and monitor windows, Amigent-Update and the
guide. `amigent-drawer` names another drawer (`"SYS:"`, `"Work:Internet/"`). It needs
AmigaOS 2.04 and a TCP/IP stack, which the build includes itself:

```yaml
step:
  - include: os323
  - include: aminetxduo
  - include: amigent
```

Nothing starts at boot and the Amiga has no key yet: set it up as Amigent's ReadMe
says. Double-click `amigentd` in the drawer, then run `amigent-setup` on the PC or Mac.
It copies `amigentd` to `C:`, starts it from `S:User-Startup` and gives the Amiga its
key.

## Recipe: graphics cards

Two RTG systems have includes, and both set up the graphics card the build names
in its [options](#options):

```yaml
options:
  graphics-card: zz9000
  # picasso96: "{media}/Picasso96-3.6.2.lha"   # P96 from Individual Computers
step:
  - include: os323
  - include: picasso96                # or prismrtg
  - include: boards/zz9000            # the card's own drivers, after the RTG system
```

| Include | What it installs |
|---|---|
| `picasso96.yaml` | Picasso96. By default the last shareware release, 2.0 from Aminet. `picasso96:` takes the path of another archive instead, such as the current P96 3.x you bought from Individual Computers; the path is relative to the build file, or in a media folder (`"{media}/Picasso96-3.6.2.lha"`). `picasso96-drawer` says where its Picasso96 drawer goes (default `SYS:`). |
| `prismrtg.yaml` | PrismRTG 1.4.1 from GitHub, free RTG software with its own cybergraphics.library and Picasso96API.library. It finds the card at boot; `prismrtg-screen` picks the Workbench screen (`640x480`, `800x600`, `800x600x16`, `1024x768x16`, `keep`; `auto`: 16-bit on UAE). If Picasso96 is on the disk, it moves Picasso96 aside to `SYS:Storage/Picasso96-parked`. |
| `boards/zz9000.yaml` | The MNT ZZ9000's drivers from BlitterStudio's release `zz9000-drivers` (`3.0.0-rc3`, the default, or `2.9.1`): the card's Picasso96 driver and settings, ZZ9000Net.device (`zz9000-mac` is the card's MAC address), ZZ9000AX audio for AHI and MHI, and ZZTop with the other tools. It makes `graphics-card: zz9000` the default. With PrismRTG it copies the network, audio and USB drivers and the tools itself, because the drivers' installer needs Picasso96. `zz9000-zorro: 3` installs the Zorro III screen-mode profile. `zz9000-usb: true` sets up the card's USB ports: `zzusbhw.device`, with the Neptune USB stack (`neptune.yaml`) that attaches it at boot. With 3.0, `zz9000-sdk` (on by default) installs the SDK runtime that ZZPlay, the zz9k tools and the ZZ9000AX hardware mixing need, and `zz9000-mpega` (on) the card's `mpega.library`. The drivers need the card's firmware of the same release: `zz9000-firmware` (`zorro3`, `zorro3-aga`, `zorro2`, `zorro2-2mb`, `a500`, `a500-2mb`, `a500plus`; `none` by default) puts it in `SYS:Storage/ZZ9000Firmware`, and `ZZFwUpdate SYS:Storage/ZZ9000Firmware` on the Amiga copies it to the card's microSD (never over its `ZZ9000.CFG`). The card interrupts on INT6; `zz9000-int2: true` moves all its drivers to INT2 (`ENVARC:ZZ9K_INT2`) when INT6 conflicts with another card, and jumper J4 on the card must be set to INT2 too. |

`graphics-card:` is `zz9000`, `uae` (the RTG card of WinUAE, FS-UAE or Amiberry),
`picasso4`, `picasso2`, `cv64`, `cv64-3d`, `piccolo-sd64`, `spectrum`, `retina-z3`,
`bvision`, or the name of any other card as Picasso96's installer lists it.
`rtg.yaml` lists them. A build includes one RTG system: the two can't both
be active, and including both stops the build (`options: rtg:`).

The ZZ9000 drivers' 2.9.1 installer writes two names too long for FFS, which allows 30
characters, so it fails there, on a real Amiga too:
`DEVS:Picasso96Settings.pre-ZZ9000-2.4` and the icon of
`ZZ9000Drivers_Installer.guide`. `boards/zz9000.yaml` runs it so that it writes
neither.

### The Workbench's screen mode

`screenmode.yaml` writes `ENVARC:Sys/screenmode.prefs`, as the ScreenMode prefs
editor saves it. Include it after the card's drivers, since a graphics card's mode
comes from the `DEVS:Picasso96Settings` they install:

```yaml
options:
  graphics-card: zz9000
  screenmode: 1280x720x16              # or "PAL:High Res Laced" ...
step:
  - include: os323
  - include: picasso96
  - include: boards/zz9000
  - include: screenmode
```

| Option | What it does |
|---|---|
| `screenmode` | The mode. A native one by the name ScreenMode lists it by: `PAL:` or `NTSC:` `Low Res`, `High Res` or `Super-High Res`, each also `… Laced`, and `Multiscan:Low Res` and `Multiscan:Productivity`, each also `… Laced` (spaces and case don't matter). A graphics card's as `WIDTHxHEIGHTxBITS` (`1280x720x16`; 8, 15, 16, 24 or 32 bits), as its Picasso96 settings have it, with the board's name in front when there are several cards (`ZZ9000:1280x720x16`). Any other mode by its display ID (`0x000a8004`). `""` (the default) leaves the OS's. |
| `screenmode-depth` | A native mode's bitplanes, 1 to 8 with the AGA chips (fewer without): `auto` (the default) is 4, 16 colours, or 2 for Super-High Res and Productivity without AGA. A graphics card's mode has its depth in it. |
| `screenmode-formats` | The card's pixel format for each depth, which a Picasso96 mode's display ID depends on: `"15=R5G5B5,16=R5G6B5,32=B8G8R8A8"`. `auto` (the default) knows the ZZ9000's and uaegfx's; for other cards, give it (ScreenMode names a mode's format: `16bit PC` is `R5G6B5PC`, `32bit BGRA` is `B8G8R8A8`). |

`buildhdf screenmodes IMAGE` lists the modes an image has, with the display IDs
(`--formats` as `screenmode-formats`, for a graphics card's). A Picasso96 mode's
display ID is its resolution's (as Picasso96Mode shows it, `0x50061000`) ORed
with the word `rtg.library` keeps for the pixel format: `0x000` for 8 bit; `0x100`
R5G6B5PC, `0x101` R5G5B5PC, `0x102` R5G6B5, `0x103` R5G5B5, `0x202` B5G6R5PC,
`0x203` B5G5R5PC; `0x200` R8G8B8, `0x201` B8G8R8; `0x300` A8R8G8B8, `0x301`
A8B8G8R8, `0x302` R8G8B8A8, `0x303` B8G8R8A8. The ZZ9000's 1024x768 in 16 bit is
`0x50061102`, as ScreenMode saves it on an A4000. A mode that isn't there does no
harm: the Workbench opens in the default mode. The build stops, and says why, when
a mode isn't in the card's settings or is switched off there.

## Recipe: web, mail, chat and network shares

IBrowse needs MUI, a TCP/IP stack and, for HTTPS, AmiSSL. NetSurf, a second browser,
and AmiMAIL, a mail client, need AmigaOS 3.2 instead of MUI; AmIRC, an IRC client,
needs MUI; AmiSMB mounts the shares of a NAS or a PC as drives:

```yaml
options:
  network: genet
  # ibrowse-key: "{media}/IBrowse3Key"     # your key file: the full version
step:
  - include: os323
  - include: roadshow                  # see Recipe: networking
  - include: zune68                    # MUI
  - include: ibrowse                   # IBrowse, and AmiSSL
  - include: netsurf                   # NetSurf, and AmiSSL
  - include: amimail                   # AmiMAIL, and AmiSSL
  - include: amirc
  - include: amismb
```

| Include | What it installs |
|---|---|
| `zune68.yaml` | Zune68, the free MUI replacement from its GitHub release: `muimaster.library`, the Zune preferences editor and the classes most MUI programs use. Without a `MUI:` assign, its installer makes `SYS:MUI` the `MUI:` drawer (`zune68-drawer` picks another) and assigns it in `S:User-Startup`. It makes `mui: zune68` the default. |
| `amissl.yaml` | AmiSSL 6.2 from its GitHub release, OpenSSL for Amiga programs, in one drawer, `AmiSSL:`: `Work:AmiSSL` when there is a `Work:`, else `SYS:AmiSSL`, or `amissl-drawer: "SYS:"`. The 68060 build of its libraries on a 68060. `amissl-path: false` leaves `AmiSSL:` out of the Shell's path. Needs a 68020. |
| `ibrowse.yaml` | IBrowse 3.1 from ibrowse-dev.net, and AmiSSL (`ibrowse-amissl: false` leaves it out). Without a key it is the demo; `ibrowse-key:` is the path of your key file (relative to the build file, or `"{media}/IBrowse3Key"`), copied into the IBrowse drawer. `ibrowse-drawer` says where that drawer goes (default `Work:`; a drawer below a volume ends in `/`: `"Work:Internet/"`). `ibrowse-colours` picks the toolbar images and transfer animation: `32`, `256` or `truecolour`; `auto`, the default, is `truecolour` with a `graphics-card:` and `32` without. Needs a 68020 and MUI. |
| `netsurf.yaml` | NetSurf 3.13 from netsurf-browser.org, the ReAction build for AmigaOS 3, and AmiSSL (`netsurf-amissl: false` leaves it out). The libraries it needs come from Aminet into `LIBS:`: `guigfx.library` and `render.library`, the builds for the CPU and FPU, and `codesets.library` with its character sets. The program goes into a `NetSurf` drawer in `netsurf-drawer` (default `Work:`). Needs AmigaOS 3.2, a 68020 and 32 MB to browse. |
| `amimail.yaml` | AmiMAIL 2.5, an IMAP and SMTP mail client, from Aminet, and AmiSSL (`amimail-amissl: false` leaves it out). The program goes into an `AmiMAIL` drawer in `amimail-drawer` (default `Work:`). `amimail-language: deutsch` adds the German catalog, `amimail-icon` picks the `mason` or the `classic` icon, and `amimail-sounds: false` leaves its new-mail sounds out of `SYS:Prefs/Presets/Notifications`. The accounts are set up on the Amiga. Needs AmigaOS 3.2 and a 68020. |
| `amirc.yaml` | AmIRC 3.9, the IRC client, freeware, from amirc.org: its drawer as `AmIRC` in `amirc-drawer` (default `Work:`), the 68000 build below a 68020, `vapor_toolkit.library` into `LIBS:`, and the Popplaceholder MUI class from Aminet, which Zune68 lacks, into `MUI:Libs/MUI`. Needs MUI. |
| `amismb.yaml` | AmiSMB, from Aminet: mounts SMB 2 and 3 shares as drives (`SMB0:`). Its drawer goes into `amismb-drawer` (default `Work:`); the shares are set up in its window on the Amiga, which keeps them, passwords in plain text, in `ENVARC:AmiSMB.cfg`. Runs on a 68000 with Kickstart 2.04. |

`mui:` is `zune68`, `installed` (MUI is on the disk already: a `base:` image or a
step of the build's own installed it) or `none` (the default), with which
`ibrowse.yaml` and `amirc.yaml` stop the build. `mui.yaml` lists them.

The programs that use AmiSSL each include it, so a build with several of them runs
the AmiSSL step once for each: the later runs find it installed and update it in
place.

## Recipe: a dock

```yaml
options:
  wbdock2-style: funny                 # classic, funny, lcars, spellarium, none
step:
  - include: wbdock2
```

`wbdock2.yaml` installs WBDock2 2.907, Thomas Rapp's dock, into
`SYS:Utilities` (`wbdock2-drawer: "Work:"` for another drawer, ending in `:` or `/`)
and starts it from `SYS:WBStartup` in the chosen style. The dock's programs are the
lines of its config file there (`WBDock`, or `FUNNYDOCK`, `LCARS`, `SPELLARIUM`);
its settings are the tool types of that file's icon. `none` copies the drawer only.
`screennotify.library` 1.0 from Aminet, with which WBDock follows the Workbench
screen, goes into `LIBS:` too.

## Recipe: CDs and DVDs

```yaml
step:
  - include: machines/a1200             # a CD drive on the IDE port, as the slave
  - include: os323
  - include: odfilesystem
```

`odfilesystem.yaml` installs ODFileSystem 1.0.0-rc1 from its GitHub release,
a read-only filesystem for CDs, DVDs and Blu-rays (ISO 9660 with Rock Ridge and
Joliet, UDF, HFS and HFS+, audio tracks as files), as `L:ODFileSystem`: the 68020
build on a 68020 or later. It writes the DOSDriver `DEVS:DOSDrivers/CD0`, which
mounts the drive at boot, with the icon of the OS's CD0 DOSDriver; a CD0 there
already is replaced. The drive is the machine's: its file in `machines/` gives the
options of `cd.yaml`, which any CD include shares, and the build's options change
them. Without a machine file or those options, the CD include stops the build.

| Option | Machine's | |
|---|---|---|
| `cd-device` | `scsi.device` (A600, A1200, A3000, A4000); none (A500, A2000) | The drive's device: `scsi.device` (the built-in IDE of an A600, A1200 or A4000, the SCSI of an A3000), `uaescsi.device` (WinUAE's and FS-UAE's CD drives), or a controller's own (`2nd.scsi.device`, `gvpscsi.device`…). |
| `cd-unit` | 1, the IDE slave (A600, A1200, A4000); 2, SCSI ID 2 (A3000); none (A500, A2000) | The drive's unit: the SCSI ID, 0 or 1 for the IDE master or slave, `0` for WinUAE's first `uaescsi.device` drive. |

For an emulator's CD drive:

```yaml
options:
  cd-device: uaescsi.device            # WinUAE's CD drive
  cd-unit: 0
```

ODFileSystem's own:

| Option | Default | |
|---|---|---|
| `odfs-name` | `CD0` | The drive's name, and the DOSDriver's. With another name, don't mount another CD filesystem on the same drive. |
| `odfs-control` | `""` | Mount options, e.g. `"LOWERCASE UDF"`: `LOWERCASE`, `NOROCKRIDGE`, `NOJOLIET`, `UDF`, `HFSFIRST`, `AIFF`, `FILEBUFFERS=n`, `METACACHE=n`. |
| `odfs-cdda-icon` | `true` | `ENVARC:Sys/def_cdda.info`, the disk icon of audio CDs. |
| `odfs-photocd` | `auto` | PhotoCD-DT 47.1 from its GitHub release, a DataType for Kodak Photo CD pictures (`.PCD`), through its own installer: `photocd.datatype`, its descriptor and the `PhotoCD` editor in `SYS:Prefs/DataTypes`. It needs `picture.datatype` V44: `auto` installs it on Kickstart 47 (AmigaOS 3.2) and later, `true` always, `false` never. |

## Recipe: an Amiga 3000

```yaml
system: {kickstart: "47.96", cpu: 68030, fpu: "68882"}
step:
  - include: machines/a3000
  - include: os323
```

`machines/a3000.yaml` makes the machine an A3000 (`model: A3000`, `chiprev: ECS`,
a CD drive at SCSI ID 2; the CPU stays the build's). The OS includes then install
the tools for its hardware into `C:`, from `machines/tools.yaml`, which they include
at their end: Chris Hooper's `sdmac` 1.1, which identifies and tests the SDMAC, the
WD33C93A SCSI controller and Ramsey, and `ziptest` from ZIPTest 1.1, which tests the
ZIP memory chip by chip, and `ramsey` 2.0 from ReRamsey, which shows, tests and
changes the settings of the RAMSEY DRAM controller (page, burst and skip mode, the
refresh rate; `ramsey PROBE` tries which work), and `SetBatt` 1.2 from Aminet,
which shows and sets the SCSI settings and amnesia flags the battery-backed clock
keeps. An A4000 gets `ramsey` and `SetBatt` too.
`machine-tools-drawer: "SYS:Tools/"` puts them in another drawer; `machine-tools:
false` leaves them out. A build that installs its OS another
way, such as from a `base:` disk, includes `machines/tools` after it.

`devtest.yaml` installs his `devtest` 2.0 into `C:` (`devtest-drawer`), for
any machine: it probes, benchmarks and tests block devices (`devtest -p
scsi.device`). Its write tests destroy the data on the drive they test.

## Recipe: Lha

`lha.yaml` installs Thomas Richter's LhA 40 from its home page into `C:`
(`lha-drawer: "SYS:Tools/"` for another drawer, with its icon), as its readme
recommends for `Resident Lha` and self-extracting archives (`-Qx`), and its guide
into `HELP:english` (`lha-guide:` another drawer, or `none`). An Lha in `C:` that
is newer stays. The URL has no version: a build gets the release that is there then.

## Recipe: sound (AHI)

```yaml
options:
  ahi-mode: "0x2000d"                  # Paula: HiFi 14 bit stereo++
  ahi-frequency: 22050
step:
  - include: ahi
```

`ahi.yaml` installs AHI 6.0, Martin Blom's retargetable audio system, from Aminet as
its readme lists the files (AHI 6 has no installer): `ahi.device`, the AHI prefs
editor, `AddAudioModes`, the `AUDIO:` handler (`ahi-audio`: mounted at boot from
`DEVS:DOSDrivers`, or kept in `SYS:Storage/DOSDrivers`, or `none`), the catalogs, and
its guide (`ahi-guide`). Paula's driver is Henryk Richter's 4.33 update; `ahi-card`
adds a sound card's driver from AHI's drivers archive (`toccata`, `prelude`,
`concierto` for the Picasso IV, ...). A card's own include adds its driver itself
(`boards/zz9000`).

It writes `ENVARC:Sys/ahi.prefs` as the AHI prefs editor saves it (with the `iff:`
action), so programs play at once: unit 0 and the music unit use the `ahi-mode`
(an audio mode ID; `ahi.yaml` lists Paula's) at `ahi-frequency` Hz, unit 0 with
`ahi-channels` channels. AHI 6 needs a 68020 or later: on a 68000 the build stops.

## Recipe: pictures, sounds and documents (datatypes)

`datatypes.yaml` installs datatypes, so MultiView, the Workbench and every other
program that uses `datatypes.library` can open more formats. Include it after the
OS, because it switches off the OS's own datatypes for the formats it replaces:

```yaml
options:
  datatypes-pictures: [png, jpeg, gif, webp, svg, heic]
  datatypes-sounds: [aac, flac, ogg, opus]
  datatypes-documents: [markdown, pdf]
step:
  - include: os323
  - include: datatypes
```

| Option | What it installs |
|---|---|
| `datatypes-pictures` | Picture formats, from Matthias Münch's Lumi DataTypes (freeware). The default is `[png, jpeg, gif, webp, svg]`; the others are `avif`, `bmp`, `heic`, `ico`, `ilbm`, `jxl`, `pcx`, `pnm`, `psd`, `qoi`, `tga` and `tiff`. Each class is the build for the CPU. OS 3.2's own BMP, GIF, ILBM, JPEG and PNG descriptors move to `SYS:Storage/DataTypes`, as Lumi's installers do. Needs a 68020, and `picture.datatype` 43: AmigaOS 3.1.4 or 3.2, or Picasso96 on 3.1. `jxl` needs a 68040 or later with an FPU. |
| `datatypes` | `lumi` (the default) or `warp`: who makes PNG, JPEG and WebP. `warp` runs Oliver Roberts's WarpDT installers, which build the class for the CPU with `spatch`. WarpDT is shareware: it works in full, and asks you to register after its evaluation time. |
| `datatypes-sounds` | Sound formats, each with the library that decodes it, in `LIBS:` (the build for the CPU). The default is `[aac, flac, ogg, opus]`: AAC/M4A with `faad2.library` (the FPU build with an FPU; needs a 68020), FLAC with `drflac.library`, Ogg Vorbis with `tremor.library`, Opus with `opusfile.library`. `lumisound` adds Lumi's `sound.datatype` for AmigaOS 3.2, which plays through AHI at the full rate; 3.2's own is kept as `sound.datatype.os`. |
| `datatypes-documents` | `markdown` (the default) is Serkan Dursun's markdown.datatype, through its installer, with its fonts, `freetype2.library` and `harfbuzz.library`: about 10 MB. It is made for AmigaOS 3.2 and needs a 68020. `pdf` is Marcus Gerards's PDFDatatype, downloaded from Aminet as the build runs, since its licence allows no other copies. |
| `datatypes-prefs` | `true`: LumiDTPrefs in `SYS:Prefs`, the Lumi DataTypes' settings editor. It needs MUI 3.8, NList and BetterString. |

A build stops, and says why, when the machine can't use what the options ask for.
`[]` installs none of a kind.

## Recipe: sensors (Sensei)

`sensei.yaml` installs Henryk Richter's Sensei 1.6 from Aminet, a Workbench commodity
that shows the readings of temperature, voltage and other sensors with their history,
with `i2csensors.library`, the sensor definitions and the `simplesensors` command,
which prints the readings in the Shell. The MNT ZZ9000's own temperature and voltages
need nothing more; the other sensors are on an I2C bus, which needs an I2C interface
and its `i2c.library`:

```yaml
options:
  graphics-card: zz9000
  # sensei-sensors: [auto, bme280]     # a BME280 on the I2C bus too
  # sensei-i2c: icy                    # ... of an ICY board
step:
  - include: os323
  - include: boards/zz9000
  - include: sensei
```

| Option | What it does |
|---|---|
| `sensei-sensors` | The sensors Sensei shows: their definitions go into `DEVS:Sensors`, and all of them are kept in `SYS:Storage/Sensors`. `auto` (the default) is `zz9000` with `graphics-card: zz9000`; the others are `ltc2990-bfg9060` (the BFG9060's and TK060's), `ltc2990-icy`, `ltc2990-fanny`, `max31760-fanny1` (also the CPLDICY's), `max31760-fanny2`, `am2320`, `bme280`, `bme680`, `bmp280`, `ds3231` and `mcp9808`. |
| `sensei-i2c` | The I2C interface: `none` (the default: the ZZ9000's sensors only), `icy` (an ICY board, A3000DB or CPLDICY: the driver that comes with Sensei), or an interface of i2clib40 from Aminet, whose `i2c.library` build goes into `LIBS:` and `I2CScan` into `C:`: `par`, `par2`, `par3` (parallel port), `ser` to `ser4` (serial port), `disk` (floppy port), `card` (PCMCIA) or `bcu`. |
| `sensei-drawer` | Where Sensei goes: `SYS:Tools` (the default), or `SYS:WBStartup` to start it with the Workbench. |

Sensei needs Kickstart 3.0.

## Recipe: finding software on the Amiga

Tools that search and fetch software from the Amiga itself, over its TCP/IP stack:

```yaml
step:
  - include: os323
  - include: roadshow                  # see Recipe: networking
  - include: uhctools
  - include: amipkg
  - include: aminetbrowser
```

| Include | What it installs |
|---|---|
| `uhctools.yaml` | UHC Tools: Shell commands and scripts that search and fetch from Aminet, WHDLoad, the Fred Fish discs, Modland and other archives (`aminetsearch`, `aminetget`, `whdget` …), with `aget` (HTTP and HTTPS), `sntp`, `unpack`, `head`, `tail` and more. The Aminet upload is an installer that fetches the tools from a UHC mirror; the build fetches that archive itself and sets up what the installer would: the tools in `uhctools-drawer` (`SYS:UHC`), the `UHC:` assign and Shell paths at boot, the `UHC` ENV variables and `S:uhcupdate`, which updates them. The mirror has only the latest release. |
| `amipkg.yaml` | amipkg, a package manager for AmigaOS 3.x: it installs, updates and removes programs from a signed catalog of 200+ freely-distributable ones, from the Shell (`amipkg avail`, `install`, `upgrade` …) or a GadTools or MUI window. It lives in an `amipkg` drawer in `amipkg-drawer` (`Work:`), with the catalog for browsing offline, set up as its Install script does. `amipkg-system: true` (the default) adds the `AMIPKG:` assign and Shell path at boot, as its Install-System does. Downloads from https-only hosts need AmiSSL. |
| `aminetbrowser.yaml` | AminetBrowser, a GadTools window that browses Aminet's categories, searches it, shows readmes and recent uploads, and downloads files. The build for the CPU (68000 or 68020) goes into an `AminetBrowser` drawer in `aminetbrowser-drawer` (`Work:`), with the Workbench's tool icon. |
| `neptune.yaml` | Neptune 6.5, the USB stack, a maintained fork of Poseidon (AROS Public License), from its GitHub release: the build for the CPU (68020/030, 68040 or 68060), its classes, commands, Neptune USB (needs MUI) in `SYS:Prefs`, USBEject, the VHI driver for webcams, and `neptune-tools: true` the tools for particular gadgets. `S:User-Startup` starts it (`USBStart`), then attaches the host controllers: the boards' own (`boards/zz9000` with `zz9000-usb: true`), and `neptune-hardware: "DEVICE UNIT"` one more. Needs a 68020; it does not run next to Poseidon 4.x. |

## Reference

### Job file

| Key | Type | Meaning |
|---|---|---|
| `settings` | mapping | How the script runs (below). |
| `system` | mapping | The machine being installed for (below). |
| `options` | mapping | Choices of your own for `when:` and placeholders (see [Options](#options)). |
| `volume` | list | Volumes to mount (below). |
| `assigns` | mapping | Extra assigns, `NAME: "Vol:path"`. |
| `answer` | list | Answers to the script's questions (below). |
| `command` | list | Fixed results for AmigaDOS command lines (below). |
| `vamos` | mapping | How external m68k commands run (below). |
| `keymaps` | mapping | Keymaps after the install (below). |
| `url` | string or list | Shorthand: adds `{url: …}` volumes, the job's package. |
| `host` | string or list | Shorthand: adds `{host: …, package: true}` volumes, the job's package (a folder or a file). |
| `to` | string | No installer: copy the package's drawers here. |
| `actions` | list | No installer: install steps (below). |
| `from` | string | The volume `to:`/`actions:` take package paths from (default: the first `url:` volume). |

#### `settings`

| Key | Default | Meaning |
|---|---|---|
| `script` | the installer icon of the `url:` archive | The Installer script: an Amiga path, a host file, or a path inside the step's `url:`/`host:` package (`ViNCEd/Install/Install_VNC`, for an archive whose installer no Installer icon starts). |
| `icon` | the script's path + `.info` | `@icon`. With no `script`, this icon's `SCRIPT=` tooltype picks the script. An Amiga path (`Install3.2:Install/English.info`), or a path inside the step's `url:`/`host:` package (`MUI/Install-MUI`), the same as `icon:` beside `url:`. |
| `cwd` | the icon's drawer | The current directory. |
| `sys` | none (in builds: the first target partition) | The running system: assigns `SYS:`, and `C:`, `S:`, `L:`, `LIBS:`, `DEVS:`, `FONTS:`, `LOCALE:`, `ENVARC:`… wherever those drawers exist, and those of its `S:User-Startup`. |
| `boot-dev` | none | What `C:GuessBootDev` reports, e.g. `"DH0:"`. |
| `app-name` | the installer icon's `APPNAME`, else `DemoApp` | `@app-name`. |
| `language` | `english` | `@language`. |
| `user-level` | the installer icon's `MINUSER`/`DEFUSER`, else 0 | `@user-level`: 0 novice, 1 average, 2 expert. |
| `pretend` | `false` | Dry run (also `--pretend`). |
| `max-repeats` | 100 | Stop when the same question gets the same answer this often (a loop). |
| `drawer-icon` | the system's | The icon given to drawers buildhdf creates (an Amiga path to a drawer icon). Default: `ENVARC:Sys/def_drawer.info` (GlowIcons has one), else a drawer icon of `SYS:` (`Utilities.info`, `Tools.info`, `System.info`, `Prefs.info`), else the same icons on another mounted volume (during an OS install, where `SYS:` is the Install floppy, the Workbench floppy: the picture icon.library's built-in default drawer has), else a built-in one. |

The installer icon's tooltypes are read when the icon picks the script: the installer
of a `url:` archive, or `icon` given without `script`.

#### `system`

| Key | Default | Used by |
|---|---|---|
| `kickstart` | `"40.68"` | `(getversion)`. Quote it: `"47.96"`. For 3.2 (`"47.96"`) and 3.2.2 (`"47.111"`) the ROM modules' own versions too (below). |
| `rom` | none | A Kickstart ROM image (256 or 512 KiB, not encrypted): its version and its modules' versions (below). |
| `model` | `A1200` | `C:AmigaModel`. Printed as the real one does: `A4000` is `A4000D`, `A2000` is `A2000B`. |
| `cpu` | `68020` | `(database "cpu")`, `C:CPU CPUTYPE`, `TestCPU`; also the CPU vamos emulates. |
| `fpu` | `NOFPU` | `(database "fpu")`, e.g. `68882`, `FPU40`. |
| `mmu` | the CPU's | `true` or `false`: whether the CPU has an MMU, for `when: {mmu: false}`. A 68030, 68040 or 68060 has one, unless `cpu` names an EC part (`68EC030`); a 68020 (without a 68851), a 68080 and older CPUs have none. `mmulib.yaml` starts MuFastRom and MuFastZero at boot only with one. |
| `vblank` | `50` | `(database "vblank")`: 50 PAL, 60 NTSC. |
| `chiprev` | `AGA` | `(database "chiprev")`. |
| `total-mem`, `graphics-mem` | 9437184, 1048576 | `(database …)`. |
| `os` | `AmigaOS` | `(database "os")`. |
| `resident` | none | `{name: "version"}`: `(getversion name (resident))`, `Version name RES` and `FindResident`. Wins over `rom` and `kickstart`. |
| `devices`, `ports` | none | Names `FindDevice` and `FindPort` find. |
| `boards` | none | `"manufacturer/product"` entries for `FindBoard`, e.g. `"2011/96"` (uaegfx). |

Install scripts tell ROMs apart by their modules, not by the Kickstart version. The
3.2.3 update installs Kickstart modules (softkicked with `LoadModule`) when
`exec.library` is below 47.11 or `strap` below 47 (the 3.2.2 update's limit was exec
47.10). The 3.2 ROM (Kickstart 47.96) has exec 47.7 and strap 45.1, and the 3.2.2 ROM
(47.111) exec 47.10 and strap 47.2, so both get them. For those two Kickstarts
`kickstart:` is enough. For any other ROM,
point `rom:` at its image, e.g. `rom: ../media/kick.rom`, or list the modules under
`resident:`; otherwise every Kickstart module reports the Kickstart version.

Anything else isn't in memory, and reports 0 (`Version RES` can't find it). Scripts
ask for `newlib.library`, `aros.library` and `MorphOS` to tell AmigaOS 4, AROS and
MorphOS from AmigaOS 3 (AmiSSL and IBrowse do), so on AmigaOS 3 these must be
missing. The exception is the CPU's own `68040.library` or `68060.library`, which
SetPatch loads at boot: a `cpu: 68060` machine has it.

#### `volume` entries

Each entry is one of:

| Key | Meaning |
|---|---|
| `image` | An `.adf`/`.hdf`, or an Amiga path to one on a volume listed earlier (`"AmigaOS3.2CD:ADF/Install3.2.adf"`, copied to a temporary file). `part: DH0` picks an RDB partition. OFS, FFS and PFS3. |
| `iso` | An ISO 9660 CD image (read-only). Rock Ridge names are used when the CD has them, and the Amiga protection bits and comments some CDs carry (the AmigaOS 3.9 CD). |
| `host` | A host directory, or a single file (a volume holding just it). `package: true` makes it the job's package, as the `host:` shorthand does; then `icon` names its installer icon. |
| `url` | An LHA or zip archive to download and extract (read-only), or a single Amiga program (the volume's only file), or a local `.lha` or `.zip` file, or an Amiga path to an archive on a volume listed before it (`RoadshowProduct:Roadshow-1.15.lha`, inside the archive a product comes in). Options: `sha256`, `cache: false`, `icon` (the installer icon's path inside the archive). |

Options for all of them: `name` (the volume name; default: the volume label, or the
archive's name), `device` (e.g. `DH0`), and `write: true` to allow changes (default:
read-only).

#### `answer` entries

| Key | Meaning |
|---|---|
| `value` | The answer (required). askbool and startup: true/false, 1/0 or a choice label; askchoice: an index or label; askoptions: a bitmask, or a list of labels and indexes; askstring/askdir/askfile: text; asknumber: a number. |
| `function` | Only this ask function, e.g. `askoptions`, or `startup` (below). |
| `prompt` | A regex, searched case-insensitively in the prompt. |
| `nth` | Only the nth matching question. |
| `always` | Also answer it when the user level hides the question (default `false`). |
| `when` | Only on a machine this matches (see [Choosing by the machine](#choosing-by-the-machine)). |

Only `value` is required. An entry without `function` matches every ask function, and
one without `prompt` every question. A `prompt` alone is usually enough; add
`function` when the regex also matches a different kind of question, such as an
askbool and an askdir that both mention a partition (see `examples/os32.yaml`).

The first matching entry wins. `buildhdf questions SCRIPT --yaml` prints a complete
list, with `function` in every entry.

`startup` is an Installer statement, not an ask function, but in expert mode the
Installer shows its `prompt` and lets the user confirm the change to
`S:User-Startup`. buildhdf makes that a yes/no question with the function name
`startup`, default yes; answer `false` to leave User-Startup alone. Below expert
level the change is made without asking, so the answer needs `always: true` (as
for TitleShadow, whose script sets the level to average with `(user 1)`):

```yaml
answer:
  - {function: startup, prompt: TitleShadow needs to be installed, value: false, always: true}
```

#### `command` entries

| Key | Meaning |
|---|---|
| `match` | A regex matched case-insensitively against the command line (required). |
| `rc` | The return code to report (default 0). The command is not run. |
| `output` | Text for its output (written to `>file` or `TO file`). |
| `run` | `true`: run the real command, then apply `env`. |
| `env` | `{NAME: value}`: ENV: variables to set afterwards. |

MultiView, AmigaGuide, More, Ed and IconEdit are always skipped (return code 0).

`(rexx SCRIPT ARGS)` is matched as the line `rx SCRIPT ARGS`. buildhdf can't run ARexx
scripts, so a rule must decide the result (`run: true` isn't possible); without one the
step stops and names the line:

```yaml
command:
  - {match: '^rx \S*Setup\.rexx', rc: 0, env: {SetupDone: "1"}}
```

#### `vamos`

| Key | Default | Meaning |
|---|---|---|
| `enabled` | `true` if vamos is installed | Run external m68k commands under vamos. |
| `path` | `"C:"` | Command search path, comma-separated. |
| `timeout` | 600 | Seconds per command. |
| `args` | none | Extra vamos arguments. |
| `exe` | buildhdf's launcher | Another vamos command. |

#### `keymaps`

| Key | Default | Meaning |
|---|---|---|
| `install` | none | Keymaps to keep in `DEVS:Keymaps`; all others are removed. |
| `active` | `usa` | The boot keymap, written to `Prefs/Env-Archive/Sys/input.prefs` (`usa` is in ROM: no file). |
| `sources` | none | Where missing keymaps are copied from, e.g. `["Storage3.2:Keymaps"]`. |
| `mount` | none | Images to mount for this step (the installer may have ejected them). |
| `target` | `@default-dest` | The installed system. |

#### `actions` entries

Each entry is named by its first key. Package paths may use wildcards (`#?`) in drawer
names, which must match exactly one drawer. Any entry can have a `when:`, and any path a
`{cpu}` placeholder or a choice by CPU (see [Choosing by the machine](#choosing-by-the-machine)).

| Action | Options | Does |
|---|---|---|
| `copy: PATH` | `to` (required), `newname`, `contents`, `icons`, `version-check`, `optional` | Copies a file (with its icon), a drawer (into `to`, with its icon; `contents: true` copies what's in it), or a pattern. `version-check: true` keeps an installed newer version. Missing drawers in `to` are created with icons (not under `LIBS:`, `C:`…; `icons: false` turns this off). `icons: false` on a pattern copies just what it matches, not the matching files' icons (`"Docs/~(Long.guide.info)"` leaves one icon out). `optional: true` skips a source that isn't there, where the step otherwise stops: an OS's own file that a package replaces, on the OS versions that have it. |
| `makedir: PATH` | `icon` | Creates a drawer. |
| `delete: PATH` | `all` | Deletes a file or empty drawer; `all: true` deletes a drawer with its contents. |
| `protect: PATH` | `flags` (required) | Changes protection bits, e.g. `"+e"`, `"-d"`. |
| `startup: NAME` | `lines` (or `command`) | Writes a `;BEGIN NAME … ;END NAME` section in `S:User-Startup`. |
| `assign: NAME` | `path` (required), `section` | An `Assign NAME: path` line in its own User-Startup section. |
| `tooltype: ICON` | `set` (`{KEY: value}`; `null` removes), `default-tool`, `stack` | Edits an icon. |
| `textfile: PATH` | `text` | Writes a text file. |
| `iff: PATH` | `form` (required), `chunks` (required) | Writes a binary IFF file, such as a prefs editor saves: `FORM` of the `form` type (`PREF`), then the `chunks` in order, each `{ID: [fields]}`. A field is `"TYPE VALUE"`, big-endian: `u8`, `u16`, `u32`, `i8`, `i16`, `i32`, `bool` (the Amiga's 16-bit BOOL: `true`, `false`), `fixed` (16.16: `0.9`), `text` (Latin-1, no terminator) or `hex` (bytes: `00ff`). Values take placeholders (`"u32 {ahi-mode}"`); a chunk of odd size gets IFF's pad byte. `ahi.yaml` writes `ENVARC:Sys/ahi.prefs` with it. |
| `insert: LINES` | `into` (required), `before` or `after`, `optional` | Inserts a line, or a list of lines, into an existing text file, before or after the first line that matches a regex (case-insensitive); with neither, at the end. A line that matches nothing fails the step, unless `optional: true` (then the lines go at the end). When every line is already in the file, nothing changes, so rebuilding onto an image doesn't add them twice. For lines whose place matters, such as `S:Startup-Sequence`; `startup:` always appends a section to `S:User-Startup`. |
| `replace: REGEX` | `in` (required), `with` (required), `optional` | Replaces every line of an existing text file that matches a regex (case-insensitive) with the `with` line, or a list of lines; `with: []` removes the matching lines. A regex that matches nothing fails the step, unless `optional: true`, or the `with` lines are already in the file (a rebuild onto an image that already has the change). |
| `screenmode: MODE` | `depth`, `chiprev`, `formats`, `autoscroll` | Writes `ENVARC:Sys/screenmode.prefs` (see [The Workbench's screen mode](#the-workbenchs-screen-mode)): a native mode by name, a Picasso96 mode as `WIDTHxHEIGHTxBITS`, its display ID worked out from the image's `DEVS:Picasso96Settings` when the action runs, with the card's pixel `formats` (`{16: R5G6B5, 32: B8G8R8A8}` or `"16=R5G6B5,32=B8G8R8A8"`), or a hex display ID. `depth` is a native mode's bitplanes (`auto`), `chiprev` the machine's (`"{chiprev}"`), for the most it allows; `autoscroll: false` turns autoscroll off. |
| `run: LINE` | `failat` | Runs an AmigaDOS command line. A return code of `failat` or more fails the step: 10 by default, as in an AmigaDOS script, so a warning (5, e.g. `Search` finding nothing) doesn't. A higher `failat` lets more through (`failat: 21`: everything up to AmigaDOS's FAIL, 20); `failat: 5` fails on warnings too. |
| `unsnapshot: PATH` | `all` | Clears the saved positions of the icons in a drawer, so Workbench places them; `all: true` includes its drawers, all the way down. Any other path, such as a program (`SYS:Prefs/GUI`) or an icon (`Work:X.info`), does just its icon. `disk.info` is left alone. |

### Build file

| Key | Type | Meaning |
|---|---|---|
| `target` | mapping | The hardfile to create (below). |
| `system` | mapping | The machine, for every step. It overrides a step's own `system`. Included files can add to it (see [Sharing steps](#sharing-steps-with-include)). |
| `options` | mapping | Choices for every step, over the defaults of the included files (see [Options](#options)). |
| `media` | text or list | The folders `{media}/...` paths are looked for in first, relative to the build file (see [Media](#media)). |
| `volume` | list | Volumes mounted in every step. A step's volume with the same `name` or `device` replaces one. |
| `step` | list | The jobs and base disks, in order. A failing step stops the build. |

#### `target`

| Key | Default | Meaning |
|---|---|---|
| `image` | (`image` or `disk` required) | The hardfile to write. |
| `disk` | | A whole disk to write instead, e.g. `/dev/disk4` (see [Building onto a real disk](#building-onto-a-real-disk)). |
| `size` | `500Mi` | The image's size (`1Gi`, `300Mi`). A disk is used whole. |
| `overwrite` | `false` | Replace an existing image; erase a disk. |
| `create` | `true` | `false`: use the existing image or disk as it is. |
| `manifest` | `true` | Write what each step installed, and the versions, beside the image (`a1200.manifest.txt`); `false`: don't; a path: write it there. See [Looking inside an image](#looking-inside-an-image). |
| `rdb-cyls` | from the drivers' sizes | Cylinders reserved for the RDB. |
| `partition` | one bootable `DH0` `Workbench` partition | The partitions (below). |
| `filesystem` | none | File system drivers to put in the RDB (below). |

`partition` entries: `name` (the device, e.g. `DH0`; required), `label` (default: the
name), `size` (`300Mi`, `50%`, or `rest` for the last one), `bootable`, `boot-pri`,
`dostype` (default `DOS3`; e.g. `PDS3` for PFS3), `fs` (the format; default
the one of the `dostype`: `DOS1` is plain FFS, as Kickstart 1.3 needs, `DOS3`
international FFS, and PFS types are `pfs3`), `max-transfer` and `mask` (the partition's
MaxTransfer and Mask, as in HDToolBox, e.g. `max-transfer: 0xFFFFFF`; defaults
`0x1FE00`, which every IDE/SCSI controller copes with, and `0x7FFFFFFE`), and `icon`
(the volume's icon, below).

A new partition has no `Disk.info`, and Workbench shows a volume without one as a floppy
disk. So when the steps are done, each partition without one gets a hard disk icon from
the ones the OS installed in `ENVARC:Sys` on its own partition: `def_work.info` (a drive
with a screwdriver) for a partition labelled `Work`, `def_harddisk.info` (a plain drive)
for the others, and `def_sys.info` for the OS's partition, which usually keeps the
`Disk.info` its installer wrote: a `Disk.info` that is there stays. AmigaOS 3.2 has these
icons; on 3.1, which has none of them, nothing is written. A partition's `icon:` changes
this: a name gives `ENVARC:Sys/def_<name>.info` (`harddisk`, `work`, `sys` ...), a file is
an icon on the host (relative to the build file, or `"{media}/Data.info"`), and `none`
writes nothing. A name or a file replaces a `Disk.info` that is there. What is written is
always a disk icon: another kind (a drawer, a tool, a project) gets the disk type, and
the drawer window a disk opens if it has none.

```yaml
  partition:
    - {name: DH0, label: System, size: 2Gi, bootable: true}
    - {name: DH1, label: Work, size: 20Gi}           # def_work.info
    - {name: DH2, label: Games, size: rest}          # def_harddisk.info
    # - {name: DH2, label: Games, size: rest, icon: icons/Games.info}
```

`filesystem` entries: `dostype` (required), then either `file` (a host file) or
`image`, `part` and `path` (a file on another image, e.g. `L/pfs3aio` on an installed
3.2.2 hardfile), and optionally `version` (quoted).

#### `step` entries

A step is either `job: file.yaml` (a job file, relative to the build file), the
sections of a job file inline, `include: file.yaml` or `include: name` (see
[Sharing steps](#sharing-steps-with-include)), or a `base:`. Extra keys:

| Key | Meaning |
|---|---|
| `name` | Shown in the build output (default: the job file or the archive's name). |
| `url` | Shorthand: the step's package archive(s). |
| `host` | Shorthand: the step's package as host folder(s) or file(s). |
| `icon` | With one `url` or `host`: the installer icon inside that package. |
| `when` | Only on a machine this matches; on others the step is skipped (see [Choosing by the machine](#choosing-by-the-machine)). Also on an `include:` step. |
| `fail` | A message: the build stops there with it, as an error. With `when:`, an include's check of the build's options (`aminetxduo.yaml` stops a build without `network:`). A `fail:` step has only `name:` and `when:` besides. |

A step with `base:` (and at most `name:` and `when:`) copies a source disk into the target
instead of running a job. `base:` is one mapping or a list of them:

| Key | Default | Meaning |
|---|---|---|
| `image` / `iso` / `host` / `url` | (one required) | The source: a hardfile or ADF, an ISO, a host directory, or an LHA archive. It is opened read-only. |
| `part` | every partition | `image` only: one source partition. |
| `to` | the same device name, else the first partition | The target partition. With several source partitions and no `part`, each goes to the target partition with its own name, and a missing one is an error. |
| `path` | the whole volume | A drawer inside the source: its contents are copied. |
| `dest` | the partition's root | A drawer inside the target to copy into (created if missing). |

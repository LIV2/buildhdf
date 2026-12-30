# buildhdf

Build ready-to-use Amiga hard disks from a YAML file, unattended.

buildhdf runs real Amiga Installer scripts (the LISP-like language of `C:Installer`) on
Linux or macOS and applies what they do to Amiga disk images (`.hdf`, `.adf`) through
[amitools](https://github.com/cnvogelg/amitools). You describe the machine, the
partitions and the software you want; buildhdf creates the hardfile (or writes a CF/SD
card), runs each installer with your answers, and leaves you a disk ready to boot.

The **AmigaOS 3.1** install (six floppies) and the **AmigaOS 3.2** install (from the CD
ISO, plus the 3.2.3 update) both run end to end, with nothing skipped.

## What it's for

- **Reproducible emulator setups.** Rebuild the same Workbench 3.2.3 hardfile for
  your emulator whenever you like, with the same answers, packages and keymaps every
  time.
- **Preparing a card for a real Amiga.** Partition a CF or SD card, put the PFS3
  driver in the RDB and install the OS onto it straight from a USB card reader.
- **Installing Aminet packages in bulk.** List archive URLs; buildhdf downloads each
  one, finds its installer from its icon and runs it.
- **Layering onto an existing system.** Start from an installed hardfile and add
  packages, your own files and startup tweaks on top.
- **Testing Installer scripts.** List every question a script can ask, do a dry run,
  and log every file operation it makes.

## Example

```yaml
# a4000.yaml: buildhdf build a4000.yaml
target:
  image: a4000.hdf
  size: 1Gi
  overwrite: true
  partition:
    - {name: DH0, label: Workbench, size: 300Mi, bootable: true}
    - {name: DH1, label: Work, size: rest}

system:                                               # the machine, for every step
  kickstart: "47.96"
  model: A4000
  cpu: 68040

step:
  - include: os323                                    # AmigaOS 3.2, 3.2.3, latest MMULib
  - url: http://au.aminet.net/util/moni/xSysInfo.lha  # its installer runs, found from its icon
  - url: http://au.aminet.net/util/moni/SnoopDos.lha  # no installer: copied to a drawer
    to: "Work:SnoopDos"
```

`os323` is one of the include files that come with buildhdf (`buildhdf includes`
lists them); it finds the AmigaOS CD and update in your media folder. See
`examples/a4000-32.yaml` for the full version, `examples/a1200.yaml` for a build put
together from include files, and `examples/` for the rest.

## Features

- **Runs real Installer scripts**: the full language, including procedures, the ask
  functions, `copyfiles`/`copylib`, `startup`, `tooltype`/`iconinfo`, `getsum` and
  `.Z` unpacking. There is no ARexx: a job's `command:` rule decides what a `rexx`
  statement returns.
- **Scripted answers**: match questions by ask function and prompt;
  `buildhdf questions` lists everything a script can ask and prints a starting
  `answer:` list.
- **Many kinds of volume**: `.adf`/`.hdf` images (OFS, FFS, PFS3), ISO 9660 CDs, host
  folders, LHA and zip archives from a URL or disk, and `RAM:`. An image can live on another
  volume, such as an ADF on the CD.
- **Packages without an installer**: copy drawers with their icons, add assigns and
  `User-Startup` sections, edit tooltypes, set protection bits, and unsnapshot icons so
  Workbench lays them out.
- **AmigaDOS commands**: common ones are done natively; any other m68k command runs
  under vamos against the same volumes, with read-only sources protected.
  AmigaDOS scripts (`execute`) work too.
- **A machine profile**: model, CPU, FPU, Kickstart or ROM image, expansion boards and
  resident modules. Hardware probes (`TestCPU`, `FindResident`, `AmigaModel`,
  `Version RES`, …) answer from it.
- **Disk layout**: RDB partitioning, OFS/FFS/PFS3 partitions, file system drivers in the
  RDB, and base disks copied in from an existing system.
- **Real disks**: writes straight to a CF/SD card or USB disk, refusing internal,
  mounted or in-use disks.
- **Fast rebuilds**: the image after each step is cached, so a rebuild runs only the
  steps that changed, and those after them. Downloads are checked for a newer release
  each build (`--no-update-check` uses the cached copies as they are).
- **Builds from parts**: include files that include others, each adding steps and
  perhaps the machine (`machines/a1200` sets the model, the chipset and where a CD
  drive is; `boards/68060` sets `cpu: 68060`). Steps, answers and
  actions can depend on the machine (`when: {cpu: ">=68040"}`), and paths and answers
  can pick the build for its CPU (`{cpu}`, or `{68060: x.060, default: x.000}`).
  Includes offer options the build file sets: `options: {glowicons: false, mmulib: false}`.
  Ready-made includes, installed with buildhdf and named without a path
  (`include: os323`), install AmigaOS 3.1, 3.1.4 and 3.2.3, MMULib, xSysInfo, WHDLoad,
  Kicksmash's programs and network driver,
  and the Roadshow, AmiTCP_NG and AmiNetXDuo TCP/IP stacks, set up for the network
  adapter the build names (`network: genet`, or a BlueSCSI's or ZuluSCSI's Wi-Fi
  with `boards/daynaport`), and Picasso96 or PrismRTG with the
  MNT ZZ9000's drivers, set up for the graphics card it names (`graphics-card: zz9000`),
  with the Workbench in the screen mode it names (`screenmode: 1280x720x16`),
  the IBrowse and NetSurf web browsers with Zune68 (MUI) and AmiSSL, the AmiMAIL
  mail client, the AmIRC IRC client, AmiSMB for network shares, the WBDock2 dock,
  ODFileSystem for CDs, DVDs and Blu-rays (with PhotoCD-DT), UHC Tools, amipkg and
  AminetBrowser, the Neptune USB stack, the A3000's sdmac and ZIPTest, ramsey and SetBatt for the A3000 and
  A4000, devtest, and LhA.
- **Looking inside images**: list, print, copy out and compare the files of `.hdf`,
  `.adf` and `.iso` images, and list the versions of their programs. Each build writes
  a manifest beside the image: what every step installed, and the versions.
- **Extras**: AmigaOS 3.2 virtual floppies (`DAControl`) and keymap selection.

## The window

`buildhdf-gui` is a window for the same work, for when you'd rather not write YAML:

![The buildhdf window](docs/gui.png)

- **Disk and Amiga**: the image or card to make, its partitions and their
  icons, and the machine.
- **Software**: what to install, in order: the include files that come with buildhdf,
  Aminet URLs, and your own archives and folders.
- **Options**: every choice the build's includes offer, with its help.
- **YAML**: the build file itself. The other pages change only the values you edit in
  it, so your comments and layout stay. Edit → Undo takes back changes made on any page.

**Check** and **Build** save the file, then run the `buildhdf` command on it and show
its output. Before it writes a real disk, the window shows which one and asks. **Tools**
has the rest: browse an image and copy files out of it, compare two images, list a
script's questions, run a job file, and empty the step cache.

Install it with the `gui` extra (`buildhdf[lha,gui]` in the command below), then run:

```sh
buildhdf-gui               # or: buildhdf-gui a4000.yaml
```

For a start menu entry on Linux, copy `packaging/buildhdf-gui.desktop` to
`~/.local/share/applications/`, and `src/buildhdf_gui/icon.svg` to
`~/.local/share/icons/hicolor/scalable/apps/buildhdf-gui.svg`. `buildhdf-gui` must be on
your `PATH`.

## Installing

buildhdf runs on Linux and macOS with Python 3.11 or newer. Install it with pip
straight from GitHub, into a virtual environment of its own:

```sh
python3 -m venv ~/.venvs/buildhdf
~/.venvs/buildhdf/bin/pip install 'buildhdf[lha] @ git+https://github.com/LIV2/buildhdf.git'
~/.venvs/buildhdf/bin/buildhdf --help
```

To run it as just `buildhdf`, link it into a folder on your `PATH`, such as
`~/.local/bin`:

```sh
ln -s ~/.venvs/buildhdf/bin/buildhdf ~/.local/bin/buildhdf
```

pip installs everything else buildhdf needs, including amitools and vamos, which runs
the m68k programs that installers call.

**LHA archives.** The `[lha]` extra installs `lhafile`, a Python LHA extractor.
On Linux, install [Lhasa](https://fragglet.github.io/lhasa/) as well
(`sudo apt install lhasa`). buildhdf tries it first and falls back to `lhafile` for
the archives it can't extract. On macOS, nothing else is needed. Zip archives need
nothing extra.

**Other platforms.** vamos's m68k emulator (`machine68k`) comes ready-built for macOS
and x86-64 Linux. Elsewhere, for example on ARM Linux, pip compiles it, which needs a C
compiler and the Python headers (`sudo apt install build-essential python3-dev`).

**Updating.** Run the same `pip install` with `--force-reinstall`. The version number
doesn't change with every commit, so `--upgrade` alone keeps the copy you have.

### Your AmigaOS files

AmigaOS itself isn't included. A build finds your copies in a media folder: the
build's `media:` folder, a folder of `BUILDHDF_MEDIA`, `media/` beside the build, or
`~/.local/share/buildhdf/media` (see
[Media](docs/configuration.md#media)). The examples (in this repository's
`examples/` folder) and the tests expect them in a `media/` folder in a clone of the
project (copies or symbolic links; it is in `.gitignore`):

| File | Used by | Test variable |
|---|---|---|
| `media/adf/amiga-os-310-*.adf` | the 3.1 floppies: `examples/os31.yaml`, the `os31` include | `BUILDHDF_ADF_DIR` |
| `media/AmigaOS3.2CD.iso` | the 3.2 CD: `examples/os32.yaml`, `a4000-32*.yaml` | `BUILDHDF_OS32_ISO` |
| `media/workbench-322.hdf` | an installed 3.2.2 hardfile (`base:` steps, the pfs3aio driver) | `BUILDHDF_WB322_HDF` |
| `media/AmigaOS-3.2.3.lha` | Hyperion's 3.2.3 update: the `os323` include | `BUILDHDF_OS323_LHA` |
| `media/AmigaOS39.iso` | the AmigaOS 3.9 CD: its Rock Ridge names and Amiga protection bits | `BUILDHDF_OS39_ISO` |
| `media/Roadshow.lha` | Roadshow 1.15 as sold (or `media/Roadshow-Demo-1.15.lha`): the `roadshow` include | |

## Usage

```sh
buildhdf build BUILD.yaml          # create a hardfile (or card) and run several installs on it
buildhdf run -c JOB.yaml           # run one Installer script against some volumes
buildhdf questions SCRIPT --yaml   # list a script's questions as a starting answer: list
buildhdf check BUILD.yaml          # what a build would do, and what would stop it, writing nothing
buildhdf options BUILD.yaml        # the options its includes offer, with their choices
buildhdf includes                  # the include files that come with buildhdf
buildhdf parse SCRIPT              # syntax check
buildhdf ls IMAGE [DH0:C]          # the partitions of an image, or the files at a path
buildhdf cat IMAGE DH0:S/Startup-Sequence
buildhdf get -R IMAGE DH0:Prefs    # copy files or drawers out of an image
buildhdf diff OLD.hdf NEW.hdf      # what differs between two images
buildhdf manifest IMAGE            # the versions of the commands and libraries on it
```

All options, the job and build file syntax, and every configuration key are in
[docs/configuration.md](docs/configuration.md).

## Development

Work from a clone, with an editable install so your changes take effect without
reinstalling:

```sh
git clone https://github.com/LIV2/buildhdf.git
cd buildhdf
python3 -m venv .venv
.venv/bin/pip install -e '.[dev,lha,gui]'
.venv/bin/pytest
```

Tests whose AmigaOS files are missing are skipped, and so are the window's without the
`gui` extra. The test variables in the table
above point the tests at files elsewhere (absolute paths).

## Built on amitools

buildhdf is built on [amitools](https://github.com/cnvogelg/amitools), Christian
Vogelgsang's Amiga toolkit for Python, which does much of the heavy lifting here:

- **vamos**, its AmigaOS emulator, runs the m68k programs that installers call: the
  `C:` commands, and the tools packages bring with them. They run against the same
  volumes buildhdf works on.
- **rdbtool** and **xdftool** create the hardfile, its RDB partitions and their file
  systems.
- **amitools.fs** reads and writes the OFS, FFS and PFS3 volumes inside disk images.

buildhdf uses amitools as released. Where vamos has a bug or lacks something buildhdf
needs, buildhdf patches it at run time, in its own process only (see
`src/buildhdf/vamos_launcher.py`).
amitools is free software under the GNU GPL, version 2 or later.

## License

buildhdf is free software, licensed under the GNU General Public License, version 2
only (GPL-2.0-only). See [LICENSE](LICENSE).

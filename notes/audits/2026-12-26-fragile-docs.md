# Fragile content in the docs and website, 2026-12-26

Statements that go stale from release to release or run to run, found by reading every page of
`docs/`, the README and the landing page. Line numbers are those of commit 6153c76, before the
change that removed them. What is supported now lives in [`support.yaml`](../../support.yaml), and
CONTRIBUTING.md has the rule for new pages.

`docs/platform-support.md` was rewritten as a whole and has no rows here.

| Pattern | Changed |
| --- | --- |
| Test diary | 80 |
| One-off measurement | 19 |
| Support list in prose | 8 |
| Release archaeology | 12 |
| Third-party version in prose | 11 |
| Time word (yet, today) | 2 |
| Our bench's own setup | 7 |
| Page about itself | 5 |
| Contradiction or error | 19 |
| All | 163 |

## Changed

| Where | Pattern | Was | Why |
| --- | --- | --- | --- |
| README.md:60 | Test diary | It's tested on a reference bench with an nRF52840 DK, an nRF5340 DK, an ESP32-C3, an FRDM-MCXA153 and an FRDM-IMX93 running Linux.... | The board list had gone stale (it lacked the nRF54L15, nRF9160, ESP32-C6 and ESP32-S3), and this text is also the docs' home page. |
| README.md:65 | Test diary | HIL Lab doesn't control SD muxes or boot modes. Support for fastboot and the Nordic PPK2 is experimental and has never run on ha... | Per-driver test status and gaps belong in the support tables, which now list all three. |
| docs/ansible.md:17 | Test diary | [set it up](deploying.md) first. | Keeps the one status a reader needs, by link. |
| docs/ansible.md:19 | Test diary | ## What has been tested Both playbooks ran with ansible-core 2.21 and HIL Lab 0.19.0 against two Ubuntu 24.04 virtual machines and... | Test diary of two virtual machines. |
| docs/ansible.md:181 | Test diary | The example playbooks don't include this task, and it hasn't been tested with Ansible. | Test diary. |
| docs/ansible.md:191 | Test diary | In the test above, the USB serial driver was in a separate package, linux-modules-extra, installed only for the old kernel. | Refers to the removed test; the cause stays. |
| docs/audit-log.md:81 | Release archaeology | Lease events written before 0.16.1 don't name an attempt, so any attempt of the job matches them. | The log keeps 400 days, so readers can still have such events, but the release number doesn't help them. |
| docs/bench-guide.md:9 | Our bench's own setup | The reference bench is a Raspberry Pi 4 (Debian 13, aarch64) with two nRF52840 DKs, an ESP32-C3, an ESP32-S3 and a VIA VL817 USB h... | Lists the maintainers' own bench. |
| docs/bench-guide.md:18 | Support list in prose | Linux host (Raspberry Pi 4/5 with 4 GB+, or any x86 mini PC) | Names a Pi 5, which platform support lists as untested. |
| docs/bench-guide.md:22 | Test diary | (an INA219 module with a 10 Ω shunt, or an experimental Nordic PPK2) | Driver status belongs in platform support; the row links to the instruments page. |
| docs/bench-guide.md:126 | Our bench's own setup | The probe-rs flash driver needs the [probe-rs](https://probe.rs/docs/getting-started/installation/) CLI on the bench host. The r... | The version and install path of one bench. |
| docs/bench-guide.md:188 | Contradiction or error | (or its upstream cable): on Linux, once the hub enumerates again, HIL Lab checks the quarantined hub or port and runs a canary on... | Says a Mac needs a manual requalify; concepts.md, operating.md, the changelog and uhubctl.hub_seen say hubs return by themselves on macOS too. |
| docs/bench-guide.md:312 | Test diary | Idle-current tests, such as the demo's tests/hil/test_power.py, need a meter in series with the board's supply. An INA219 module... | Repeats the PPK2 driver's status, which the driver table has. |
| docs/bench-guide.md:335 | One-off measurement | loses it for about 15 s on every board boot | One bench's measured outage. |
| docs/bench-in-ci.md:22 | Page about itself | No setup times have been measured for this level. | The page talks about its own measurements; "level" is retired. |
| docs/bench-in-ci.md:35 | Contradiction or error | There is no sizing guidance yet for a coordinator: no CPU, memory or disk figures by number of stations or runs a day. A coordinat... | Sizing guidance exists. |
| docs/bench-in-ci.md:144 | Contradiction or error | There are no figures here for what such a VPS needs. | Sizing guidance exists and is linked under "What you need". |
| docs/bench-in-ci.md:158 | Test diary | No test runs an agent through an https:// proxy. The documented route is --coordinator https://... with WebSocket upgrade pass... | Test diary; the check stays. |
| docs/bench-in-ci.md:235 | Release archaeology | HIL Lab 0.19.0 and later also read those variables by themselves. Not yet verified on GitLab itself: the command ran in the same i... | Release archaeology and a test diary; support.yaml lists GitLab. |
| docs/bench-in-ci.md:308 | One-off measurement | With the default wait: 10m, a test job on a 0.18.1 coordinator with no worker ended broken (no_worker) 602 s after hil subm... | One run on an old release. |
| docs/bench-in-ci.md:317 | One-off measurement | No measurement exists for the console over a WAN. The numbers in [remote stations and workers](remote-agent.md#console-timing-acro... | Diary of what was measured. |
| docs/ci-submit.md:105 | Release archaeology | The job runs on pushes to the default branch and when you start a pipeline by hand. It sets GIT_STRATEGY: none, because the coor... | Which releases needed the flags is history; the current one reads the variables (cli/submit.py). |
| docs/ci-submit.md:115 | Test diary | Not yet verified on GitLab itself. The job's command ran in the same image with GitLab's variables set by hand, against a real coo... | Test diary; the status is in support.yaml's untested list. |
| docs/ci-submit.md:279 | Contradiction or error | \| Anywhere else \| origin's URL \| The current branch \| HEAD \| | The table put GitLab CI under 'Anywhere else', against the GitLab section and cli/submit.py. |
| docs/commands.md:14 | Contradiction or error | Scaffolds a plan, a sample test and an inventory. On Linux it fills the inventory from the boards it finds on USB \| | It detects boards on macOS and Windows too, as macos.md, windows.md and hillab.station.detect say. |
| docs/concepts.md:128 | Time word (yet, today) | checked; one with a power driver only when the driver can say the power is on, which today is uhubctl on Linux. A board missing... | "Today" dates the page; the limit is real (presence.py, uhubctl.powered). |
| docs/config-format.md:296 | Contradiction or error | \| kind \| required \| github or oidc \| | ProviderConfig in src/hillab/home.py and identity.md have four kinds. |
| docs/config-format.md:299 | Contradiction or error | \| issuer \| none \| oidc: the issuer URL \| | The key exists in the schema and identity.md but was missing from this table. |
| docs/deploying.md:66 | Third-party version in prose | * Publish the port on the host's loopback only (-p 127.0.0.1:8470:8470) and put a reverse proxy in front ([below](#https-and-web... | A uvicorn version in prose goes stale with every image build; the limit stays. |
| docs/deploying.md:81 | Third-party version in prose | is a complete example with the coordinator, PostgreSQL 16 and Caddy. The database URL and password are compose secrets, and only C... | The compose file states its own PostgreSQL version; storage.md has the minimum. |
| docs/deploying.md:91 | One-off measurement | A coordinator that runs no jobs is small. Its load follows the number of boards busy at the same moment, not the number you have.... | Raw measurements from simulated boards on one desktop CPU. |
| docs/deploying.md:114 | One-off measurement | PostgreSQL itself needs little: 80 MB of memory in a lab of 12 boards, and about 7 KB of disk for each job. Disk is what grows. In... | One lab's memory, disk and run figures; the explanations that hold for any lab stay. |
| docs/desk-bench.md:20 | Page about itself | This page picks a host, lays out the pieces and links to the reference for the detail. Nothing here has a measured time. | The page talks about its own measurements. |
| docs/desk-bench.md:25 | Test diary | Any of these can be the host. What each can do, and how well it's been tried: \| Host \| Cost \| Switching a board's power \| Instrume... | Drops the "Tried" column of machines tested; the host table has the status. |
| docs/desk-bench.md:57 | Our bench's own setup | ; the VIA VL817 is the hub the reference bench uses. Read [Things | The maintainers' own hub. |
| docs/desk-bench.md:79 | Test diary | That setup was started once by hand on a Mac, and the agent registered. Not yet verified: do a full hardware run on a bench host w... | Test diary. |
| docs/desk-bench.md:123 | Test diary | Not yet verified: run an agent and a coordinator on a Mac with the firewall on. | Test diary; the firewall instruction stays. |
| docs/desk-bench.md:125 | Test diary | Boards plugged into a Mac have had little testing. Pulling a board's power or cable mid-test hasn't been tried on a macOS bench ho... | Test diary. |
| docs/desk-bench.md:141 | Test diary | !!! warning "Windows: not yet verified" Everything above is verified on one Windows 11 laptop, not on a mini PC. These steps are u... | Warning box of unverified items; support.yaml lists the mini PC, probes and WSL2. |
| docs/desk-bench.md:353 | Test diary | This unit runs the agent of a Raspberry Pi 4 (Debian 13) with six boards. After a reboot the agent started about 20 seconds into t... | One Pi's reboot and restart times. |
| docs/desk-bench.md:373 | Test diary | The unit runs the agent of a mini PC (Ubuntu 26.04) with three boards, and passed the same checks as the Pi: a reboot with nobody... | One mini PC's record; the troubleshooting tip stays. |
| docs/desk-bench.md:395 | Test diary | On an Apple-silicon MacBook (macOS 27), with a coordinator on the same machine: plutil -lint accepts the plist, launchctl boots... | Two Macs' test records and an earlier recipe (D); how it behaves stays. |
| docs/desk-bench.md:423 | Test diary | The agent dials out and listens on nothing, so Windows Firewall needs no rule. These files run the agent of a Windows 11 laptop wi... | One laptop's record; the script's own 10 s delay replaces the measured 11 s. |
| docs/desk-bench.md:441 | Test diary | Nothing to do on a Pi without a desktop: a Raspberry Pi 4 on Debian 13 ran its agent for five days without suspending. To check yo... | One Pi's uptime. |
| docs/desk-bench.md:454 | Test diary | The mini PC above ran for two weeks without it and never suspended. journalctl \| grep "suspend entry" shows whether yours has. | One mini PC's uptime. |
| docs/desk-bench.md:461 | Test diary | Not yet verified: that the agent stays connected through a long idle stretch with only these settings. | Test diary; the command to check it stays. |
| docs/desk-bench.md:471 | Test diary | With these settings a Windows 11 laptop on AC power ran its agent for four days without sleeping. | One laptop's uptime. |
| docs/desk-bench.md:488 | Test diary | This is the layout that has run: a Windows laptop as an agent of a Linux coordinator, with each Windows board's sibling on a Raspb... | Turns the maintainers' layout into advice. |
| docs/desk-bench.md:497 | Test diary | A coordinator in WSL2 beside a Windows agent hasn't been tried. | WSL2 is listed as untested in platform support. |
| docs/desk-bench.md:522 | Test diary | These commands have run from Linux and from a Windows 11 laptop. Not yet verified: lab console, flash and forward from a Mac... | The host table has this row. |
| docs/desk-bench.md:546 | Contradiction or error | lives in agent.env (Windows, Linux) or agent.token (the Mac sketch), readable only by you, and is never written in a command l... | The launchd files use agent.env too; no file uses agent.token. |
| docs/desk-bench.md:577 | Test diary | Not yet verified on a bench: this comes from the [config format](config-format.md#health) and the changelog, and no one has record... | Test diary. |
| docs/desk-bench.md:588 | Test diary | This has run before: pulling a cable on a Windows bench host gave broken and a retry on a Raspberry Pi, and the Linux drill is i... | One bench's drill record. |
| docs/desk-bench.md:648 | Test diary | This ran through hil submit --test wrong-on-purpose --only hardware against a shared lab on an nRF52840 DK (2026-12-20): the job... | A dated test record. |
| docs/esp-idf.md:12 | Third-party version in prose | HIL Lab supports ESP-IDF v6.1 (tested with 6.1.1). Only the machine that builds needs ESP-IDF. | The tested patch release is in tool-versions. |
| docs/esp-idf.md:33 | Test diary | environment itself, so you don't need to activate it first. ESP-IDF from eim has been tested on Windows only. | Diary about one installer on one system. |
| docs/esp-idf.md:122 | Third-party version in prose | * On the ESP32-S3, some apps hang before app_main. With QEMU esp_develop_9.2.2_20260417, the [demo project](https://github.com... | Names one QEMU build; the symptom is what the reader meets. |
| docs/first-board.md:16 | Page about itself | The board stays plugged into the machine you work on. Nothing on this page has a measured time. The first build is the slow part,... | The page talks about its own measurements. |
| docs/first-board.md:28 | Support list in prose | The device under test. An nRF52840 DK and an ESP32-C3 DevKitC are the boards the docs have run \| Any board your plan targets. One... | Lists tested boards as if they were the support list; "level" is retired. |
| docs/first-board.md:63 | Test diary | Install SEGGER J-Link and nrfutil with brew install --cask segger-jlink nrfutil. nrfjprog, which Nordic has deprecated, does... | Drops the Mac testing diary, which the board and host tables contradict. |
| docs/first-board.md:173 | Test diary | A J-Link on a Windows PC has two, and the DK's console was the second | States the fact, not what one PC showed. |
| docs/first-board.md:199 | Test diary | This was tested on an nRF54L15 DK with driver: none: the scaffolded test passed with no manual reset, and the boot banner arrive... | One run on one board. |
| docs/first-board.md:330 | Test diary | **One PC, with the board plugged into it.** hil run runs on Windows itself: it builds with your plan's command, flashes the boar... | One laptop's test record and a warning box; the WSL2 route stays, with its status linked. |
| docs/first-board.md:342 | Test diary | and builds the firmware. This has run too, with the coordinator on Linux. It is the layout [A bench on your desk](desk-bench.md#wi... | Test diary. |
| docs/guides.md:43 | Test diary | What each guide can do depends on your operating system. Linux is the reference platform; macOS and Windows 11 have gaps, and some... | "Written but unverified" diary, and guides no longer link to rows of their own. |
| docs/hosts.md:18 | Test diary | Tailscale and Ansible have been tested with HIL Lab, as far as their pages say. Balena and NetBird are untested. | Test diary; the table has the list. |
| docs/hosts.md:77 | Test diary | That setup is untested. | Balena is in the untested table, linked above. |
| docs/identity.md:50 | Test diary | other identity services speak OpenID Connect, so use oidc for them. The kinds differ in which allow-list entries they accept. | One link where an admin picks a provider replaces the two diary notes below. |
| docs/identity.md:134 | Test diary | Not yet verified: login and groups with a real Google account or Workspace. This follows Google's documentation and is tested agai... | Support status, already under untested in support.yaml. |
| docs/identity.md:174 | Test diary | Not yet verified: login and groups with a real Entra tenant. This follows Microsoft's documentation and is tested against a fake p... | Support status, already under untested in support.yaml. |
| docs/install.md:5 | Contradiction or error | Every command in these docs comes in both forms: pick a tab once and every page follows. | Not true: the quickstart and first-board guides show only uv. |
| docs/instruments.md:10 | Test diary | The State column says Proven where a run on real hardware exists and Experimental where it doesn't. [Platform support](platform-su... | Its own Proven/Experimental vocabulary, and terms (Verified, Implemented) that platform support no longer uses. |
| docs/instruments.md:41 | Test diary | \| gpiod (GPIO) \| Yes, through libgpiod v2. Proven on a Raspberry Pi \| No. The gpiod package installs on Linux only \| No. Same... | Test status mixed into what each driver needs. |
| docs/instruments.md:51 | Test diary | Not yet verified: nobody has run a PPK2 from macOS or Windows, and ppk2-api has no platform marker. The Shelly plug's drivers ar... | Diary; and it says the Shelly package labels itself experimental, but its code says proven. |
| docs/instruments.md:59 | Our bench's own setup | The wiring below is for a Raspberry Pi bench host and an nRF52840 DK, the combination the reference bench runs. Other boards need... | The reference bench as the reason for the example. |
| docs/instruments.md:65 | Test diary | the board's supply. A Nordic PPK2 (driver: ppk2) is experimental; set it up as the [inventory format](inventory-format.md#ppk2)... | Repeats the driver's status. |
| docs/instruments.md:309 | Test diary | * **PPK2.** It samples at 100 kHz and averages down to the rate you ask for. None of this has run on a PPK2. | Diary; the reader still needs to know not to trust the numbers blindly. |
| docs/instruments.md:315 | One-off measurement | network. On an nRF52840 DK and a Pi 4 the demo measures about 60 µs from press to LED. | A latency from one board and one host. |
| docs/instruments.md:316 | One-off measurement | * **The board's own leakage.** An nRF52840 DK in its default power mode reads 13 to 19 µA asleep, because the on-board debugger le... | A range read on one DK. |
| docs/instruments.md:323 | Test diary | * The PPK2 driver is experimental: it has never run on a PPK2. | Third mention of the PPK2 driver's status on the page. |
| docs/inventory-format.md:132 | Test diary | barebox support is written from barebox's source and has not run on a board yet. It needs the recovery driver with a recovery_c... | Diary; status is in platform support. |
| docs/inventory-format.md:168 | Test diary | Linux boards whose U-Boot speaks fastboot. Experimental \| | Status belongs in the platform support table. |
| docs/inventory-format.md:174 | Test diary | A Nordic Power Profiler Kit II. Experimental \| | Status belongs in the platform support table. |
| docs/inventory-format.md:189 | Test diary | hil lab show and hil lab check name any experimental driver a station uses, and every attempt that opens one records it. | With the table's labels gone, says what experimental means and where the list is. |
| docs/inventory-format.md:265 | Test diary | Experimental: it has never run on a board. For Linux boards whose U-Boot speaks fastboot, such as NXP's i.MX boards. It stops U-Bo... | Diary replaced by a link and the caution a reader needs. |
| docs/inventory-format.md:309 | Our bench's own setup | Proven on the reference bench's nRF52840 DK, nRF5340 DK and FRDM-MCXA153. Reads SEGGER RTT through the board's debug probe, using... | Lists the reference bench's boards. |
| docs/inventory-format.md:331 | Release archaeology | unschedulable, saying why. An image it can't read that way (no ELF, or a stripped one) is placed as before. If it then runs here... | "As before" refers to an earlier release. |
| docs/inventory-format.md:337 | Third-party version in prose | J-Link probes need SEGGER's J-Link software, which pyOCD reaches through pylink-square (pyOCD installs it). J-Link software V10... | Keeps the requirement and the symptom, drops how an older library misreads the version. |
| docs/inventory-format.md:354 | Test diary | Experimental: it has never run on a PPK2. A meter instrument (see [Meters](#meters)). Needs ppk2-api (hillab[hardware]). | Diary replaced by a link. |
| docs/linux-boards.md:8 | Contradiction or error | whole disk image, which takes minutes rather than seconds. Booting it goes through U-Boot, a kernel and a login. The [plan format]... | "Minutes rather than seconds" contradicts the page's own figure of about 30 s. |
| docs/linux-boards.md:14 | Test diary | zlib, lzo and bzip2 and an SSH server. Both have built and run on the reference bench, and no CI job runs them. | What was run, and by whom. |
| docs/linux-boards.md:31 | Third-party version in prose | A Yocto build runs kas build in the kas container image (ghcr.io/siemens/kas/kas:5.5, pinned by digest). It needs a Linux mach... | The image tag changes with releases; tool-versions has it. |
| docs/linux-boards.md:37 | One-off measurement | The first build of core-image-minimal for QEMU took 2 h 21 min with 8 CPUs, and the cache grew to about 60 GB (one run, on a sha... | One run's time and disk use, and the planned size of the maintainers' machine. |
| docs/linux-boards.md:111 | Test diary | * fastboot uses U-Boot's fastboot over USB. Use it for boards whose U-Boot supports USB. It is experimental: it has never run on... | Diary replaced by a link. |
| docs/linux-boards.md:137 | Test diary | Not yet verified: the exact command that writes the .itb to the eMMC the first time (for example uuu in serial download mode,... | A note to the maintainers inside a user guide. |
| docs/linux-boards.md:195 | Test diary | Not yet verified: nothing in the repository says how the reference bench's canary was produced. A human should confirm that a buil... | A note to the maintainers inside a user guide. |
| docs/linux-boards.md:268 | Test diary | nmcli connection add type ethernet ifname enx024a57000001 con-name hillab-board ipv4.method disabled ipv6.method link-local. Not... | Two diaries merged into one check the reader can run. |
| docs/linux-boards.md:279 | One-off measurement | ## What the lab can't do yet HIL Lab has no way yet to switch a board's boot mode or to move its SD card between the host and the... | "Yet", a note to the maintainers, and a section of timings from one bench. |
| docs/macos.md:3 | Test diary | A Mac works well as a coordinator and can serve as a bench host, with the gaps listed below. Linux is the reference platform, and... | CI schedule and a log of what was run on one Mac. |
| docs/macos.md:26 | Third-party version in prose | Zephyr builds work with Zephyr SDK 1.0.1 and a Zephyr 4.5 west workspace. Install the SDK with west sdk install -t arm-zephyr-eab... | Version pair, one build time, and a workaround for an old Zephyr that HIL Lab applies itself. |
| docs/macos.md:51 | Test diary | macOS has no /dev/serial/by-id. Name console ports with port: usb:&lt;serial number> instead, which resolves through pyserial on... | Which boards it was tried with. |
| docs/macos.md:62 | Test diary | uhubctl works on macOS. It was tested with uhubctl 2.6.0 on an Intel MacBook Pro running macOS 13, with a VIA VL817 hub. Install... | One Mac, one version, one hub. |
| docs/macos.md:73 | Contradiction or error | ### Application firewall The firewall was off on the reference Mac. If yours is on, allow incoming connections for the Python that... | Diary, the reference Mac's firewall, and a gap that is fixed: uhubctl's hint no longer mentions udev on macOS. |
| docs/operating.md:129 | Test diary | station per port behind it. A Shelly plug comes back the same way once it answers again. A piece you drained needs a command. To r... | Says what to do when automatic recovery doesn't happen, in place of the 'not yet verified' line. |
| docs/operating.md:139 | Test diary | Not yet verified on real hardware: a hub replugged on a Mac, and a Shelly plug that lost its power. | Test diary. |
| docs/operating.md:348 | Contradiction or error | \| auth/ \| People's names pinned to their provider ids (pins.json) \| | Left out access.json, which storage.md lists and the code writes (service/auth/access.py). |
| docs/operating.md:512 | Release archaeology | Records carry a schema_version. Records written by 0.16 and later are version 2; HIL Lab still reads version 1 records ([rec... | The release that changed it doesn't matter; which versions are readable does. |
| docs/plan-format.md:287 | Third-party version in prose | It runs in the kas image (ghcr.io/siemens/kas/kas:5.5, pinned by digest) unless the build names its own runtime. With | The kas version changes with releases and is in the tool versions table. |
| docs/plan-format.md:350 | Release archaeology | The same as with: { sim_length: ... }, kept for older plans. Set it in one place or the other \| | Both spellings work; when each arrived doesn't help the reader. |
| docs/plan-format.md:536 | Release archaeology | - bsim's sim_length can also be set on the variant itself, as older plans do. Set it in one place or the other. | Release history; the rule is what matters. |
| docs/platforms.md:17 | Contradiction or error | Projects built with idf.py for the ESP32 family. Tested on boards with pytest, including Unity test apps. | The table below and esp-idf.md say ESP-IDF runs in QEMU too. |
| docs/platforms.md:40 | Test diary | over the board's USB network link; fastboot is experimental \| | Uses platform support's word for the status, with a link. |
| docs/platforms.md:45 | Support list in prose | \| Tested on the reference bench \| nRF52840 DK, nRF5340 DK, FRDM-MCXA153 \| ESP32-C3 \| FRDM-IMX93 \| | A partial copy of the board table that already disagreed with it. |
| docs/platforms.md:75 | Contradiction or error | Linux is the reference platform for every part of HIL Lab. A Mac can run the coordinator and serve as a bench host; see [macOS](ma... | Leaves out hil run on Windows, which windows.md opens with. |
| docs/quickstart.md:15 | One-off measurement | ## How long it takes {#how-long-it-takes} Installing the toolchain is most of it. One timed run of the Zephyr route on Linux, in a... | Tables of one machine's timings; two durable sentences replace them. |
| docs/quickstart.md:75 | Contradiction or error | platform-support.md#try-it-no-hardware | The old guide anchor no longer exists. |
| docs/quickstart.md:90 | Test diary | Not yet verified: this guide on macOS with Zephyr has one manual run on an Apple-silicon Mac that passed, which no CI job repeats,... | Test diary; the tables list these statuses. |
| docs/quickstart.md:117 | Test diary | This guide works on Windows itself, with Zephyr and with ESP-IDF. See [HIL Lab on Windows](windows.md#what-has-been-tested) for wh... | Test diary and a link to a section about what ran; one link gives the WSL2 status. |
| docs/quickstart.md:166 | Third-party version in prose | Then point Zephyr at that QEMU. The one in Zephyr SDK 1.0.1 doesn't start on Windows, because [a DLL is missing](https://github.co... | Names the symptom instead of an SDK version. |
| docs/quickstart.md:234 | Test diary | the run fails its host-OS requirement: there is no green Yocto run on either. | The refusal is the limit; the run history adds nothing. |
| docs/quickstart.md:251 | Release archaeology | If your HIL Lab doesn't have --emulated yet, use hil init, and add --only emulated to hil run below. | The docs describe the current release. |
| docs/quickstart.md:265 | Release archaeology | If your HIL Lab refuses --emulated here, it's older than 0.19.0: leave it out, and use hil run --builds-only below. | Instructions for releases before 0.19.0. |
| docs/quickstart.md:279 | Release archaeology | With a HIL Lab older than 0.19.0, leave my-image as a plain directory, not a git repository: the oeqa test ends broken with... | Release archaeology and one run's result. |
| docs/quickstart.md:377 | One-off measurement | The first build took 2 h 21 min and about 60 GB of disk in the run described in [How long it takes](#how-long-it-takes). Later bui... | One run's time and size, linking to a section that goes. |
| docs/remote-agent.md:90 | Release archaeology | --advertise http://bench1:8790 is the older way to connect. The agent listens on the network (0.0.0.0:8790) and the coordinato... | 'The older way ... still works' is history; what the option does is what the reader needs. |
| docs/remote-agent.md:156 | One-off measurement | On the reference bench (a Pi 4 agent and a MacBook coordinator), freezing the agent mid-test gave this result: the console wait fa... | One freeze test on the reference bench; the table above already states the limits. |
| docs/remote-agent.md:172 | One-off measurement | Measured on the reference bench, with a MacBook on Wi-Fi as coordinator and a Pi 4 agent, a test timing a 1 s LED toggle between t... | Jitter runs from three benches; the paragraph above says what the buffer guarantees. |
| docs/remote-agent.md:187 | One-off measurement | When the network varies by more than the buffer, the attempt gets a link_jitter note, and its verdict stands. On that link, 15 o... | Drops one link's attempt counts, keeps the limit. |
| docs/simulation.md:29 | Test diary | Two examples cover it. Both have run on the reference bench, and no CI job runs them: | Who ran the examples. |
| docs/simulation.md:39 | Contradiction or error | Simulators are Linux programs. You can run them on a Linux host, or anywhere Docker or Podman runs, inside a container runtime pin... | "Anywhere Docker or Podman runs" contradicts the table below, where Windows isn't supported. |
| docs/simulation.md:48 | One-off measurement | bsim tests an amd64 image and Docker Desktop will emulate it. examples/ble-link then takes about 7 minutes, including BabbleSi... | A time from one machine. |
| docs/simulation.md:53 | Support list in prose | Where each provider runs, by host operating system: | Points to the source of truth for status. |
| docs/simulation.md:59 | Test diary | \| qemu \| Yes. Zephyr's SDK ships QEMU, and HILLAB_QEMU_BIN overrides the one it finds \| Install QEMU with brew install qemu.... | Diary, and a fault of one SDK version. |
| docs/simulation.md:65 | Test diary | !!! warning "Windows: not yet verified" Running HIL Lab inside WSL2 should give you the Linux column, but nobody has tried it. | WSL2 is in platform support's list of untested setups. |
| docs/simulation.md:153 | Time word (yet, today) | hil check refuses what HIL Lab doesn't run yet: | "Yet" promises a plan. |
| docs/simulation.md:205 | One-off measurement | Simulated time runs far faster than real time: ten seconds of a BLE connection take about 0.1 s. The variant's sim_length settin... | One run's speed, and a note about older plans, which keep working without it. |
| docs/simulation.md:234 | One-off measurement | examples/ble-link measures the same things both ways: one notification a second, and GATT write throughput. Throughput is about... | Throughput from one run. |
| docs/storage.md:266 | Support list in prose | The daemon can copy records to an S3-compatible bucket (AWS S3, RustFS, Ceph, Garage, MinIO and others). The records stay on the c... | The list of products read as a support list, and only one is tested in CI. |
| docs/tailscale.md:18 | Our bench's own setup | ## What has been tested HIL Lab's own lab runs its coordinator and Linux and macOS agents over a tailnet, and GitHub-hosted jobs s... | The maintainers' own network and a test diary. |
| docs/tailscale.md:80 | Test diary | If the tailnet has other uses, merge this into your policy instead of replacing it. Rules only add | Replaces "not verified exactly as written" with what to check. |
| docs/tailscale.md:233 | Test diary | Not yet verified with HIL Lab. | Test diary. |
| docs/tailscale.md:247 | Third-party version in prose | Tailscale describes Funnel as beta, and limits its bandwidth. | A third party's release status rots; the Funnel page is linked above. |
| docs/tailscale.md:270 | Test diary | answers 404. Not yet verified with HIL Lab; [webhooks from the internet](deploying.md#webhooks-from-the-internet) explains the set... | Test diary; the check stays. |
| docs/tailscale.md:276 | One-off measurement | **An agent drops for about 15 seconds whenever a Linux board boots.** | A measured duration from one host. |
| docs/team-lab.md:26 | Page about itself | SQLite is the default and the docs say to use PostgreSQL in production ([deploying](deploying.md#the-image)). | The docs cite themselves. |
| docs/team-lab.md:28 | Contradiction or error | * Linux for anything that sandboxes untrusted code. Sandboxes and workers are Linux-only today; see [platform support](platform-su... | Sizing guidance exists; "today" rots, and workers aren't refused on macOS. |
| docs/team-lab.md:55 | Page about itself | At this level the coordinator has several agents, one per bench host, each with its own agent token. An agent's name belongs to... | "Level" is retired. |
| docs/team-lab.md:74 | Test diary | Workers and --builds are Linux-only in practice: Linux is the tested path, macOS has no recorded evidence, and Windows is refuse... | Test diary; the table has the status. |
| docs/team-lab.md:92 | Our bench's own setup | It is a tool for the reference bench, not a command, so read it before you run it. | The script takes any coordinator and labs; it isn't tied to one bench. |
| docs/team-lab.md:124 | Test diary | Not yet verified: no recorded run of this exact check. | Test diary; the page already says what to do if the check fails. |
| docs/team-lab.md:127 | Contradiction or error | ## What this level doesn't cover * **Sizing.** No guidance for CPU, memory, disk or database by stations and runs. * **Scale.** No... | Sizing guidance exists, labs.md defines the classes, and the rest is in the support tables. |
| docs/windows.md:7 | Contradiction or error | The coordinator, workers, sandboxes, native_sim, BabbleSim, simulated networks and Yocto need Linux or macOS. See [platform supp... | Says these run on "Linux or macOS", but Yocto and native_sim need Linux; and describes CI. |
| docs/windows.md:22 | Third-party version in prose | - **Zephyr's emulated tests need QEMU from winget.** The one in Zephyr SDK 1.0.1 doesn't start on Windows. [Try it, no hardware](q... | A fault of one SDK version. |
| docs/windows.md:30 | Test diary | ## What has been tested On a Lenovo laptop running Windows 11 Pro, hil run on its own: a host test, a smoke test on an nRF54L15... | A log of runs on one laptop; platform support, linked at the top, has the status. |
| docs/windows.md:234 | Test diary | These files run the agent of a Windows 11 laptop (25H2) with an nRF54L15 DK and an ESP32-C6. After a reboot the agent started 17 s... | One laptop's reboot and restart times. The text above already says the task starts at boot, before anyone signs in, and restarts the agent after 10 seconds. |
| docs/windows.md:257 | One-off measurement | - Heavy builds can slow down an agent on the same PC. Three ESP-IDF builds at once made one lose touch with its coordinator, and i... | One incident on one PC. |
| docs/windows.md:264 | Test diary | - CMSIS-DAP probes, probe-rs and CH34x bridges haven't been tried on a Windows bench host yet. | The list is in platform support. |
| docs/writing-drivers.md:4 | Support list in prose | lines, a meter, or some other instrument. HIL Lab's own drivers (serial, uhubctl, west, esptool, pyocd, probe-rs, gpi... | A partial driver list that grows with each release; the next section links to the full one. |
| docs/writing-drivers.md:14 | Support list in prose | Check the [drivers that come with HIL Lab](inventory-format.md#drivers) first: a USB hub's port switching, the common flash tools... | Repeats the driver list, with a count of meters that goes stale. |
| docs/writing-tests.md:192 | Test diary | On a station with a meter (an INA219, or a Nordic PPK2, which is supported but experimental) or GPIO lines wired to the board, tes... | Names the two meters and the PPK2's test status, which the drivers table holds. |
| examples/ci/gitlab-ci.yml:18 | Release archaeology | # The repo, branch and commit come from GitLab's variables. HIL Lab 0.19.0 and later read # them without the flags too. Exit code:... | Release archaeology in a file that ci-submit.md includes. |
| website/index.html:118 | Test diary | We cut power, pulled cables and dropped the network mid-test on our own bench. Every one came back &lt;code>broken&lt;/code>. A wire tha... | A drill on one bench, told as proof. The behaviour is the durable part. |
| website/index.html:238 | Support list in prose | &lt;dd>west, pyOCD, esptool, USB power switching and serial are built in.&lt;/dd> &lt;dd class="detail">&lt;a href="docs/platform-support/">Wh... | A partial list of tools (it already lacked probe-rs) that grows with releases. |

## Looked at and kept

| Where | Text | Why it stays |
| --- | --- | --- |
| docs/ansible.md:129 | The coordinator may refuse the older agents until | Mixed versions are a state readers meet during an upgrade. |
| docs/audit-log.md:97 | an in-process run (hil run with no daemon) from before those were audited | Readers can still have such runs in a log kept for 400 days; it names no release. |
| docs/bench-guide.md:152 | VL817 (USB IDs 2109:2817 / 2109:0817) works. | An example of a hub that works, which the udev rule below needs. uhubctl's list is linked beside it. |
| docs/bench-guide.md:277 | %h/zephyr-sdk-1.0.1 | A version inside an example unit file. |
| docs/bench-in-ci.md:252 | Two releases that share a protocol number connect | Mixed coordinator and agent versions are a state readers meet. |
| docs/bench-in-ci.md:327 | the run took about 20 minutes to end | Follows from two product timeouts, not a measurement. |
| docs/ci-submit.md:156 | from a coordinator older than this option | A newer client can meet an older coordinator. |
| docs/ci-submit.md:309 | An older coordinator doesn't record the link | Mixed versions. |
| docs/commands.md:100 | Copies the roles an older config.yaml holds | This command migrates an older config that readers still have. |
| docs/concept-mapping.md:14 | Labgrid's exporter needs to be reachable over SSH | A design difference that explains the row, with no version attached. |
| docs/concepts.md:163 | asks it every 15 seconds | The product's own interval, not a measurement. |
| docs/config-format.md:104 | No longer gives anyone a role. | The coordinator refuses to start with the old key, so readers still meet it. |
| docs/config-format.md:274 | No longer gives anyone lab-admin. | Same: the old key stops the coordinator. |
| docs/dashboard.md:272 | HIL Lab 0.18.2.dev102 | Sample output. |
| docs/deploying.md:32 | python:3.12-slim-bookworm, pinned by digest | Describes what the published image contains. |
| docs/deploying.md:114 | \| Up to 100 boards \| 2 fast CPUs, 4 GB \| | The sizing recommendation. |
| docs/desk-bench.md:163 | A port stays off at least 5 s before power returns | A product default (off_time). |
| docs/desk-bench.md:303 | has nrfutil 9.0.0, JLinkExe, ... | Sample output. |
| docs/desk-bench.md:671 | (the numbers vary) | Tells the reader the error's numbers are illustrative. |
| docs/esp-idf.md:98 | on the ESP32, ESP32-C3 or ESP32-S3 | The chips the QEMU provider accepts, part of the product. |
| docs/extending.md:122 | The current version of every group is 1. | The product's own contract, and authors need the number. It agrees with hillab.extensions. |
| docs/extending.md:200 | forge kind github api 1 hillab 0.17.0 | A version in illustrative sample output. |
| docs/first-board.md:281 | This is an nRF54L15 DK there: | Introduces illustrative output. |
| docs/first-board.md:317 | This is an nRF54L15 DK on a Windows laptop: | Introduces illustrative output. |
| docs/first-board.md:362 | or leave canary out for now | Advice to the reader, not product state. |
| docs/identity.md:130 | Google lists nested groups only for Workspace Enterprise Standard | A provider limit that decides whether groups work for the reader. |
| docs/identity.md:328 | Roles used to be in config.yaml | Migration the program forces. |
| docs/import-results.md:265 | from a CI matrix today | About the reader's setup, not the product's state. |
| docs/install.md:145 | hillab[hardware]==0.22.0 | Kept current by scripts/version_pins.py. |
| docs/install.md:178 | (zephyr: v4.5.0) | An example plan value. |
| docs/inventory-format.md:118 | U-Boot 2025.04 | Sample console text that shows what the pattern matches. |
| docs/name.md:3 | As of 0.17.0, the project formerly called Jigworks is **HIL Lab** | The page is about the rename, so the version is history. |
| docs/plan-format.md:134 | builds core-image-minimal for QEMU and for the FRDM-IMX93 | Describes an example plan, not the support list. |
| docs/plan-format.md:701 | (default 60s), which takes far less real time | Qualitative, and true of the simulator in general. |
| docs/plan-format.md:815 | such as ghcr.io/embeddedcontainers/zephyr:posix-1.0.1SDK@sha256:... | Shows the form of an image reference. |
| docs/plan-format.md:895 | An agent that hasn't sent a profile, because it runs an older version | Mixed coordinator and agent versions still happen. |
| docs/plan-format.md:911 | \| esp-idf@v6.1 (a release), esp-idf@v6.1.1 (a patch) \| | Shows the pin syntax. |
| docs/quickstart.md:180 | You need **ESP-IDF v6.1** | HIL Lab's own requirement, also in the tool versions table. |
| docs/quickstart.md:217 | eim install -i v6.1.1 | A version inside a command the reader runs. |
| docs/quickstart.md:427 | that's the Zephyr SDK's QEMU, which lacks a DLL | Tied to the exact error the reader sees. |
| docs/record-format.md:12 | The test sends ping over the console every 100 ms | Explains the sample record shown below it. |
| docs/record-format.md:226 | Older lines have no cause or agent. | Readers' own history files hold such lines. |
| docs/record-format.md:244 | This version of HIL Lab writes schema_version: "2". | Format version contract; old records still load. |
| docs/record-format.md:250 | Run records written before ci_url existed have none | Old records on disk. |
| docs/record-format.md:252 | Station histories written before the hold | Old histories on disk. |
| docs/remote-agent.md:71 | hillab 0.18.1 | Sample output. |
| docs/remote-agent.md:100 | This happens with an agent registered before names had owners | The reader can still meet this state in an old home. |
| docs/remote-agent.md:168 | matches the bench host to within a few milliseconds | What the playout buffer gives the reader, with its limit. |
| docs/storage.md:231 | use PostgreSQL 16 or newer | A stated requirement. |
| docs/tailscale.md:269 | ports 443, 8443 and 10000 | A Funnel limit the reader needs to choose the port. |
| docs/windows.md:25 | Windows gives it a clock that ticks about every 16 ms | How Windows and Python 3.12 behave, and it decides which Python to install. |
| docs/writing-drivers.md:36 | experimental_because = "not yet run on a relay board" | Example code: the reader's own driver states its maturity this way. |
| docs/writing-drivers.md:112 | Mark a driver proven once it has run on real hardware. | Tells driver authors what proven means; it isn't a claim about HIL Lab's own drivers. |
| docs/writing-plugins.md:5 | audit, auth, publish, workers and the others | Examples of plug-in names, not a support list. |
| docs/writing-tests.md:138 | With Zephyr's deferred logging, a line can wait up to a second before it's sent | Zephyr's default behaviour, not a time from one run; the reader needs it to time two boards. |
| docs/zephyr.md:14 | FRDM-MCXA153 flashed with pyOCD | Describes an example project, not the support list. |
| docs/zephyr.md:90 | zephyr: v4.5.0 | Versions inside a YAML example that shows how to pin. |

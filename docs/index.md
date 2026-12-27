---
description: HIL Lab is open-source hardware-in-the-loop testing for embedded systems. Install it, try it with no hardware, and find the guide for your lab.
---

<!-- The introduction is included from README.md (section "intro"): edit it there. -->

# ![HIL Lab](assets/design/logo/hillab-wordmark.svg#only-light){ .wordmark } ![HIL Lab](assets/design/logo/hillab-wordmark-on-dark.svg#only-dark){ .wordmark }

**Continuous verification infrastructure for embedded systems.**

--8<-- "README.md:intro"

## Get started

- **Trying it out?** The [quickstart](quickstart.md) gives a first green run with no
  hardware. The [guides](guides.md) go from there to a team lab, and
  [How HIL Lab works](concepts.md) explains the ideas behind it.
- **Choosing a platform?** HIL Lab supports [Zephyr](zephyr.md), [ESP-IDF](esp-idf.md) and
  [Yocto-based embedded Linux](linux-boards.md). [Platforms](platforms.md) compares them.
- **Writing tests?** Start with [writing a hardware test](writing-tests.md), then
  [simulation and multi-node tests](simulation.md).
- **Adding it to your CI?** [Running from your CI](ci-submit.md) shows how a GitHub Actions,
  GitLab CI or Jenkins job hands the hardware tests to HIL Lab.
- **Setting up a lab?** Start with [building a bench](bench-guide.md), then read
  [running a lab](operating.md), and [remote stations and workers](remote-agent.md) for more
  than one bench host.
- **Adding to it?** Drivers, runners, simulators, build systems and coordinator plug-ins can
  come from your own Python packages. See [extending HIL Lab](extending.md).

HIL Lab is open source under the Apache-2.0 license. Questions, bug reports and pull requests
are welcome on [GitHub](https://github.com/hillab-dev/hillab); see
[contributing](developing.md).

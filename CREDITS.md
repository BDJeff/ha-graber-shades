# Credits and licensing

The Graber Shades integration and its original dashboard code are distributed under the [Apache License 2.0](LICENSE).

## Bluetooth protocol research

Thanks to Chris Patt for documenting [Graber rail operations](https://github.com/chrispypatt/graber-blinds-ble-controller/blob/rpi5-linux-controller/docs/PROTOCOL.md) and to the [Home Assistant community](https://community.home-assistant.io/t/graber-tdbu-ble-esp32-integration/1018969). We consulted that work to cross-check observed Bluetooth characteristics, command values and limits on paired movements. This repository does not bundle the Raspberry Pi controller or ESPHome firmware. The following [upstream license](https://github.com/chrispypatt/graber-blinds-ble-controller/blob/rpi5-linux-controller/LICENSE) is included for reference and applies to Chris Patt’s work.

```text
MIT License

Copyright (c) 2026 Chris Patt

Permission is hereby granted, free of charge, to any person obtaining a copy
of this software and associated documentation files (the "Software"), to deal
in the Software without restriction, including without limitation the rights
to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
copies of the Software, and to permit persons to whom the Software is
furnished to do so, subject to the following conditions:

The above copyright notice and this permission notice shall be included in all
copies or substantial portions of the Software.

THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
SOFTWARE.
```

## Runtime dependencies

The integration uses [Python](https://docs.python.org/3/license.html), [Home Assistant Core](https://github.com/home-assistant/core/blob/dev/LICENSE.md), [aiohttp](https://pypi.org/project/aiohttp/) and [Probatio](https://pypi.org/project/probatio/) from the Home Assistant environment. The dashboard references [Material Design Icons](https://github.com/Templarian/MaterialDesign) by name through Home Assistant. These projects retain their respective licenses and are installed separately. The sample images use fictional data. The brand icon was drawn for this project.

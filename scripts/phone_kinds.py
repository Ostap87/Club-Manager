"""Write ``static/js/phone-kinds.js``: which numbers may be mobile ones, for the forms.

The server decides with ``app.core.phones.is_mobile`` (the ``phonenumbers`` library); the page
has to offer Viber, WhatsApp and Telegram by the same rule while a number is being typed,
without sending it anywhere. The file is made of the same library's data:

    python scripts/phone_kinds.py

Run it after an update of ``phonenumbers``; ``tests/unit/test_phone_kinds.py`` says when.
"""

from __future__ import annotations

import json
from pathlib import Path

import phonenumbers
from phonenumbers.phonemetadata import PhoneMetadata

TARGET = Path(__file__).resolve().parents[1] / "static" / "js" / "phone-kinds.js"

HEAD = """\
// Made by scripts/phone_kinds.py from the data of the phonenumbers library: do not edit.
// scmMayBeMobile(text): the rule of app/core/phones.py (is_mobile) for a number in a form.
// country code -> [does a zero before the number belong to calls inside the country,
// the pattern of the mobile numbers]
(function () {
  "use strict";

  var MOBILE = """

TAIL = """;

  function compact(text) {
    var number = (text || "").replace(/[\\s().-]/g, "");
    if (number.slice(0, 2) === "00") return "+" + number.slice(2);
    if (/^0[1-9]\\d{8}$/.test(number)) return "+38" + number;
    if (/^380\\d{9}$/.test(number)) return "+" + number;
    return number;
  }

  window.scmMayBeMobile = function (text) {
    var number = compact(text);
    if (!/^\\+[1-9]\\d{7,14}$/.test(number)) return false;
    for (var n = 1; n <= 3; n++) {
      var country = MOBILE[number.slice(1, 1 + n)];
      if (!country) continue;
      var rest = number.slice(1 + n);
      var mobile = new RegExp("^(?:" + country[1] + ")$");
      return mobile.test(rest) || (!!country[0] && rest[0] === "0" && mobile.test(rest.slice(1)));
    }
    return false;
  };
})();
"""


def table() -> dict[str, list[object]]:
    found: dict[int, tuple[bool, list[str]]] = {}
    every = [PhoneMetadata.metadata_for_region(r) for r in sorted(phonenumbers.SUPPORTED_REGIONS)]
    every += [
        PhoneMetadata.metadata_for_nongeo_region(code)
        for code in sorted(phonenumbers.COUNTRY_CODES_FOR_NON_GEO_REGIONS)
    ]
    for country in every:
        mobile = country.mobile.national_number_pattern if country and country.mobile else None
        if not mobile:
            continue
        trunk, patterns = found.get(country.country_code, (False, []))
        if mobile not in patterns:
            patterns = [*patterns, mobile]
        found[country.country_code] = (trunk or country.national_prefix == "0", patterns)
    return {str(c): [int(t), "|".join(p)] for c, (t, p) in sorted(found.items())}


def script() -> str:
    return HEAD + json.dumps(table(), separators=(",", ":")).replace("],", "],\n    ") + TAIL


if __name__ == "__main__":
    TARGET.write_bytes(script().encode())
    print(f"{TARGET}: {TARGET.stat().st_size} bytes")

# Phone numbers: messengers, vCard and QR

## The number on a page

Every page of the staff that shows a phone (the athlete, the lists, a team's roster, the
coaches, «Контакти», the trials, the club, the preview of a report) uses `phone_value` of `core/partials/_phone.html`:
the number (a tap calls), its copy button and the icons of the messengers. In a report the
column says `kind="phone"`. On the printable sheet of an athlete the number is a plain `tel:`
link. The name of an athlete on a marking sheet opens a window with the numbers of the
athlete, the parents and the emergency contact (`app/modules/athletes/quick_routes.py`).
The program asks nothing before a call: the phone itself does.

```html+jinja
{% from "core/partials/_phone.html" import phone_value with context %}
{{ phone_value(h.phone, _("helpers.field.phone"), text=fmt_phone(h.phone)) }}
```

The template checks the right to see the phone, as before: without it nothing of this is
rendered. Printed pages have no icons.

| Messenger | Link | Source |
| --- | --- | --- |
| Telegram | `https://t.me/+380…` | [core.telegram.org/api/links](https://core.telegram.org/api/links) |
| WhatsApp | `https://wa.me/380…` (digits only) | [faq.whatsapp.com](https://faq.whatsapp.com/5913398998672934) |
| Viber | `viber://chat?number=%2B380…` | not documented for ordinary accounts, see below |

- Viber documents links by number (`viber.me`) for registered business accounts only. The
  `viber://chat` scheme is what the applications answer to in practice; it needs Viber
  installed on the device and may change without notice.
- The call, the copy button and the messengers take one number: international and without the
  trunk zero of `+380 (0) 67…` (`app/core/phones.py`); text that is not a valid number is
  dialled and copied as written. A number that is not valid
  (a digit missing or too many) and one that is not mobile (a landline, a toll-free line)
  get no icons. Whether the person uses the messenger cannot be known from the number: the
  messenger says so itself.
- The links carry `rel="noopener noreferrer"`, and every page answers with
  `Referrer-Policy: same-origin`: the messenger's site does not learn which page, and so
  whose record, the click came from. It does learn the number: that is the link.
- The icons are drawn in `core/partials/_icons.html`; nothing is loaded from outside.

## "Save to the phone"

A contact of an athlete, of a parent, of a coach and of the private list («Контакти») has a
page with a QR code (for another phone) and a `.vcf` file (for this one).

| | Page | File | API |
| --- | --- | --- | --- |
| Athlete | `/athletes/{id}/contact` | `…/contact.vcf` | `/api/v1/athletes/{id}/contact.vcf`, `.svg` |
| Parent | `/athletes/{id}/parents/{pid}/contact` | `…/contact.vcf` | `/api/v1/athletes/{id}/parents/{pid}/contact.vcf`, `.svg` |
| Coach | `/coaches/{user}/contact` | `…/contact.vcf` | `/api/v1/coaches/{user}/contact.vcf`, `.svg` |
| «Контакти» | `/helpers/{id}/contact` | `…/contact.vcf` | `/api/v1/helpers/{id}/contact.vcf`, `.svg` |

- **Rights:** the same as for seeing the phone: `athlete.contacts`; `profile` or one's own
  card; a list that is mine or shared with me. Anybody else is refused, in the API too.
- **Contents:** name, phone, e-mail; for «Контакти» also the organization and the position
  (in the file, not in the QR code, so that a camera reads it easily). No address, birth
  date, photo, notes, or link between a parent and a child.
- **Format:** vCard 3.0 (`app/core/vcard.py`), UTF-8, escaped, lines folded at 75 octets.
- **Not cached** (`Cache-Control: no-store`); the file is called `contact.vcf`, without the
  person's name. Each opening is an `export` entry of the change log without the data.
- The QR code is drawn on the server by `segno`; it holds the contact itself, not a link, so
  it works without a connection.

## Synchronisation with the phone

What a browser and a phone can do, so that nobody expects more:

- A web page cannot write into the address book by itself, on an iPhone or on Android. A
  person always confirms adding a contact, and a later change in the program does not reach
  the phone: the contact has to be saved again.
- A list of people is exported as CSV from the athletes and from «Контакти»; CSV is imported
  into a phone through the address book of the Google or Apple account on a computer.
- A live synchronisation would need a CardDAV server in the program, with its own passwords
  for phones and a way to take the contacts back when a coach leaves. It is not built.

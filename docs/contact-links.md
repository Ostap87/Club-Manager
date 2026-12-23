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

## The ways a person likes to be reached

A user's profile, an athlete and a parent keep up to three ways in the person's order
(`contact_ways`, a JSON list: `phone`, `viber`, `whatsapp`, `telegram`, `email`, `in_app`;
`app/core/contact_ways.py`). A messenger needs a mobile number (`is_mobile`; the forms ask `static/js/phone-kinds.js`,
  made by `scripts/phone_kinds.py` from the same library). A way whose number or address is empty drops out when the record
is saved and again when it is shown, so the rest move up.

- **Asking.** `ways_field` of `core/partials/_contact_ways.html`: three selects
  (`<prefix>contact_way_1..3`), which `static/js/contact-ways.js` turns into buttons. Load the
  script on the page. The server reads them with `ways_from_form` and checks with `clean_ways`.
- **Showing.** `phone_value(..., ways=way_links(...), who=name)`: the chosen ways instead of
  the messenger icons; without a choice the icons are as before. `way_links` takes the address of the
  chat of the program as `in_app` (`staff_chat` and `cabinet_chat` of
  `app/modules/athletes/coach_contacts.py`): `""` names the way without a link, None drops it.
- The ways of athletes and parents are contacts (`athlete.contacts`). A family's change waits
  for approval, like a phone.
- `preferred_channel` of the API of the own profile is the first way; it is kept for programs
  that know no other.

## The coach's number in the cabinet

Until 23.12.2026 the cabinets showed the names of the coaches alone. Now a family also sees the
phone and the ways of a coach, at the next training and on «Тренування», when **all** of this holds:

1. the coach read on `/me` what families will see and ticked it (`user_profile.shown_to_families_at`).
   An update sets it for nobody. Taking the phone away takes the agreement away;
2. the coach is the coach of a group the athlete is in today, or of a planned private training
   from today on (`family_contacts` gets the ids from the athlete's own rows);
3. the cabinet is a parent's or an adult athlete's. An athlete under 18 with an account of
   their own (allowed from 15) sees the name alone; the parent of the same athlete sees the
   number (`sees_coach_contacts` of the portal);
4. the coach's account works and may lead trainings of this club, and the profiles are on for
   coaches; the athlete is neither archived nor deleted.

The modules name the coach (`PortalCard.coaches`, `PortalTraining.contact_of`); only the portal,
which knows whose cabinet it is, turns that into a contact. The card holds the name, the phone and the ways; the e-mail or the Telegram name only as the
address of a way the coach chose. A substitute's number is not shown. The person **responsible**
for a group is another matter: those contacts stay for the staff (`GroupService.sees_contacts`).
The coach is reminded on `/me` and in «Потребує уваги»; the administrator sees on `/admin/coaches`
(`GET /api/v1/coach-contacts`) who has agreed, without the numbers.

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

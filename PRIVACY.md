# Privacy at Identity Data

## Ano ang kinokolekta

Sa normal na pag-book, ang system ay nag-iimbak lamang ng:

- **Booking at contact details** — pangalan, email, phone, Facebook link, petsa ng stay, bilang ng guest, at piniling accommodation.
- **Extracted identity fields** — ID type, buong pangalan, birth date, address, ID number, expiration, at age.
- **Numeric face descriptors** — 128-number vectors mula sa ID photo at sa selfie camera. Hindi ito larawan.
- **Verification metadata** — stage, attempts, consent flag, timestamps, at generic failure reason.

Ang recognized OCR text ay ipinapadala nang pansamantala sa server para sa field parsing at validation, at hindi iniimbak. **Hindi** ina-upload o sine-save ang raw ID image o selfie image; nananatili ang mga ito sa browser at itinatapon pagkatapos ng OCR/face processing.

## Bakit kinokolekta

- I-verify na ang personal information sa booking form ay tumutugma sa isang ID.
- I-block ang booking hangga't hindi kumpleto ang consent-based verification.
- I-prefill ang booking form mula sa nabasang fields; kung mali ang OCR, kailangang mag-rescan ng mas malinaw na ID dahil hindi puwedeng i-edit ang extracted fields.
- Magpanatili ng audit trail ng verification result para sa resort.

## Limitasyon

Ang OCR at face similarity ay **hindi patunay na tunay ang ID**. Sinusuri lang nila ang pagkakabasa ng fields, pagkakatugma ng napiling ID type, pagiging plausible ng data, at pagkakatugma ng numeric face descriptors. Hindi nito ini-verify ang hologram, QR, issuer database, o liveness ng document.

Dahil hindi sine-save ang raw images, **walang image-based manual review**. Ang available lang sa resort ay ang extracted fields, verification metadata, at result. Kung may pagdududa, kailangang humiling ng bagong verification o makipag-ugnayan nang direkta sa guest.

## Retention

- Ang identity verification record ay itinatago **hanggang sa maging Confirmed o Completed ang booking**.
- Sa puntong iyon, ang mga field na may personal information at ang mga descriptor ay **a-anonymize/e-clear**. Ang booking reference at non-identifying verification metadata ay maaaring manatili para sa audit.
- Kung hindi natuloy ang booking, ang record ay nananatili sa session hanggang ma-reset o mag-expire ang session.
- Ang demo/sample records ay malinaw na marked bilang `is_demo=1`.

## Demo mode

Ang synthetic sample record ay **hindi public sa production**. Available lang ito kapag naka-on ang explicit development/demo flag o kapag naka-login ang admin. Hindi ito dapat gamitin para sa aktwal na guest booking.

## Consent

Bago makumpleto ang verification, kailangang i-check ng guest ang consent checkbox. Sinasabi nito na:

- lokal sa browser ang OCR/face image processing; recognized OCR text ay pansamantalang ipinapadala para i-parse at hindi iniimbak;
- numeric descriptors lang ang itinatago;
- walang raw ID/selfie image na ina-upload o sine-save; at
- hindi pinatutunayan ng check ang authenticity ng ID.

## Mga karapatan at contact

Para sa tanong tungkol sa data, pag-correct ng maling field, o pag-delete ng record, makipag-ugnayan sa resort gamit ang contact channel sa guest site. Dapat sundin ang naaangkop na data privacy requirements bago tanggalin o ibahagi ang anumang record.

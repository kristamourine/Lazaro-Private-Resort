# Data Dictionary at Business Rules

## Reservation status

| Status | Ibig sabihin |
| --- | --- |
| Pending | Bagong request, hintang staff review. Pwede pang ma-confirm o ma-decline. |
| Confirmed | Aprubado; nagsisilbing aktwal na hold sa dates. Dito nagsisimula ang occupancy. |
| Partially Paid | May na-record na payment pero hindi pa buo ang bayaran. |
| Paid | Buong bayaran na na-record. |
| Checked-in | Guest ay nag-check in na. |
| Completed | Tapos na ang stay. Pwede nang i-anonymize ang identity record. |
| Declined | Hindi inaprubahan. |
| Cancelled | Kinansela pagkatapos ma-confirm. |

**Pending hold:** isang Pending request ay itinuturing na aktibong hold sa loob ng `PENDING_HOLD_HOURS` (default: 24 oras). Paglipas ng window, awtomatiko itong ide-decline na may reason na “Auto-expired pending request” at hindi na magbloke ng availability.

## Availability at capacity

- **Overnight:** presyo = nightly rate × bilang ng gabi. Consumes room-nights.
- **Day-use:** presyo = per-person rate × bilang ng guest. Hindi consumes room-nights.
- Isang **Confirmed** reservation ay nagbloke ng overlap sa parehong accommodation.
- **Pending** reservations ay nagpapakita ng conflict sa staff view, pero hindi permanenteng nagbloke pagkatapos ng hold window.
- Booking form request ceiling: **100 guests**.
- Buong resort ay walang fixed guest limit; capacity ay nakadepende sa piniling accommodation.

## Payments

- **Revenue** = kabuuang halaga ng **verified payments**.
- **Collections** = halagang aktwal na na-record bilang payment; hindi kasama ang pending/unpaid bookings.
- **Outstanding balance** = confirmed/checked-in amount − verified payments, para sa bookings na nasa check-in date range ng filter.
- **Refund** = negatibong adjustment; binabawasan ang net revenue at collections.
- Manual ang payment confirmation. Ang QR/pay-through details ay para sa guest instructions; walang automatic gateway webhook.

## Analytics

- **Occupancy** = room-nights na ginamit ng Confirmed/Checked-in/Completed overnight bookings ÷ available room-nights sa napiling range.
- **Booking trends** = bilang ng reservation creations ayon sa petsa.
- **Status doughnut** = distribution ng reservation status sa napiling range.
- **Accommodation rank** = bilang ng bookings ayon sa accommodation.
- Lahat ng charts ay gumagamit ng database figures, hindi hardcoded sample values.

## Identity verification

| Stage | Ibig sabihin |
| --- | --- |
| upload | Kailangang pumili ng ID type at mag-upload ng clear ID image. |
| scan | Nabasa na ang OCR fields; kailangang irehistro ang face. |
| face | Kailangang kumpleto ang limang pose bago ang silent match. |
| personal | Nabasa at na-match na; naka-lock ang ID fields at kailangang magbigay ng consent. |
| verified | Tapos; pwede nang mag-proceed sa booking. |

- **Face threshold:** `0.55` Euclidean distance sa 128-d descriptors. Mas mababa = mas malapit.
- **Max attempts:** `5` face match attempts bawat verification record.
- **Mandatory poses:** `center`, `left`, `right`, `closer`, `farther`.
- **Failure copy:** “The face did not match the ID.” Walang score na ipinapakita sa guest, sa booking chip, o sa JSON response.
- **Privacy:** walang raw ID/selfie image na sine-save. Naka-annotate lang ang retention sa `PRIVACY.md`.
- **OCR handling:** raw recognized text is sent transiently for server-side parsing and is not stored; images remain in the browser.

## Audit at notification

- Ang status transitions, payments, refunds, inventory changes, at identity verification ay naisusulat sa audit/activity logs.
- Ang notifications ay may category gaya ng `Verifications`, `Reservations`, at `Maintenance`.
- Ang verification audit entry ay naglalaman ng pangalan at verify-key prefix lamang—walang similarity score.

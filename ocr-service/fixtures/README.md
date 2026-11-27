These 12 expired PNG challenges were obtained from SheApi's public
`GET /api/captcha?scene=checkin` endpoint on 2026-11-09. No account credential,
challenge ID or usable verification proof is retained. Images were labeled
visually before selecting the final OCR implementation.

This small corpus helped select preprocessing and confidence thresholds; it is
a development regression set, not an independent estimate of site-wide accuracy.
The difficult images (02 and 09) are retained rather than filtered out.

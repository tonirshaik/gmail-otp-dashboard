# Changelog

## v1.148.0 - 2026-12-12 (minor)
- feat: add more common Bangladeshi medicine names

## v1.147.1 - 2026-12-12 (patch)
- fix: ignore repeated /bill and shorten Gemini wait

## v1.147.0 - 2026-12-12 (minor)
- feat: Bangla medicine names file + auto-learn Gemini names

## v1.146.2 - 2026-12-12 (patch)
- chore: remove Google Translate from Bangla /bill, use Gemini only

## v1.146.1 - 2026-12-12 (patch)
- fix: time limits so Bangla /bill never hangs

## v1.146.0 - 2026-12-12 (minor)
- feat: waiting message and Translate failure reason on Bangla /bill

## v1.145.0 - 2026-12-12 (minor)
- feat: show Google Translate / Gemini tag on Bangla /bill

## v1.144.0 - 2026-12-12 (minor)
- feat: use Google Translate first for Bangla /bill, Gemini as fallback

## v1.143.1 - 2026-12-11 (patch)
- fix: make Bangla /bill Gemini call robust and show the reason on failure

## v1.143.0 - 2026-12-11 (minor)
- feat: understand Bangla medicine list in /bill

## v1.142.0 - 2026-12-11 (minor)
- feat: update Telegram /help with all commands

## v1.141.0 - 2026-12-11 (minor)
- feat: turn off auto-delete of my own Telegram messages

## v1.140.1 - 2026-12-11 (patch)
- fix: line break before Account on Telegram card

## v1.140.0 - 2026-12-11 (minor)
- feat: show Card label and account number on Telegram card

## v1.139.0 - 2026-12-06 (minor)
- feat: telegram /backup - on-demand encrypted backup

## v1.138.0 - 2026-12-06 (minor)
- feat: telegram /scan (photo + question, Gemini)

## v1.137.0 - 2026-12-06 (minor)
- feat: telegram /chat mode (Gemini, remembers context)

## v1.136.0 - 2026-12-06 (minor)
- feat: telegram /ask (Gemini, Bangla answers)

## v1.135.0 - 2026-12-05 (minor)
- feat: /bill photo uses Gemini (free) with OCR.space fallback

## v1.134.1 - 2026-12-05 (patch)
- fix: /bill photo - skip generic names, brand+suffix, flag unsure

## v1.134.0 - 2026-12-05 (minor)
- feat: /bill from photo (OCR.space free)

## v1.133.0 - 2026-12-05 (minor)
- feat: /bill shop price compare

## v1.132.0 - 2026-12-05 (minor)
- feat: telegram /bill medicine total price

## v1.131.4 - 2026-12-05 (patch)
- fix: /medicine remove interaction from dose, add side-effects summary

## v1.131.3 - 2026-12-05 (patch)
- fix: /medicine always load Bangla page

## v1.131.2 - 2026-12-05 (patch)
- fix: /medicine list items shown with bullets

## v1.131.1 - 2026-12-05 (patch)
- fix: /medicine reply in Bangla (medex /bn page)

## v1.131.0 - 2026-12-05 (minor)
- feat: telegram /medicine command (medex.com.bd)

## v1.130.0 - 2026-12-05 (minor)
- feat: /song one-tap youtube and in-telegram player buttons

## v1.129.0 - 2026-12-05 (minor)
- feat: telegram /song youtube search

## v1.128.0 - 2026-12-05 (minor)
- feat: telegram /stats

## v1.127.1 - 2026-12-05 (patch)
- fix: weather place spelling

## v1.127.0 - 2026-12-05 (minor)
- feat: telegram /todo and /weather

## v1.126.0 - 2026-12-05 (minor)
- feat: telegram /hisab baki-r khata

## v1.125.0 - 2026-12-05 (minor)
- feat: note-e takar ongko thakle mot jog dekhabe

## v1.124.0 - 2026-12-05 (minor)
- feat: telegram /remind

## v1.123.0 - 2026-12-05 (minor)
- feat: telegram note list has delete button per note

## v1.122.0 - 2026-12-05 (minor)
- feat: telegram /note (encrypted notes)

## v1.121.1 - 2026-12-05 (patch)
- fix: /start silent, only /help shows the list

## v1.121.0 - 2026-12-05 (minor)
- feat: english bot description and help, owner note

## v1.120.1 - 2026-12-05 (patch)
- fix: bot description wording

## v1.120.0 - 2026-12-05 (minor)
- feat: telegram bot description shown on empty chat

## v1.119.0 - 2026-12-05 (minor)
- feat: telegram /start and /help description

## v1.118.0 - 2026-12-05 (minor)
- feat: telegram auto-delete user's own messages after 30s

## v1.117.2 - 2026-12-05 (patch)
- fix: imgbb upload via cloudflare worker proxy

## v1.117.1 - 2026-12-05 (patch)
- fix: imgbb request with browser-like headers

## v1.117.0 - 2026-12-05 (minor)
- feat: telegram /upload can choose Drive or ImgBB

## v1.116.0 - 2026-12-05 (minor)
- feat: telegram /web opens sites as mini apps

## v1.115.0 - 2026-12-04 (minor)
- feat: telegram /upload asks names per photo

## v1.114.0 - 2026-12-04 (minor)
- feat: telegram /upload guided gallery upload

## v1.113.0 - 2026-12-04 (minor)
- feat: telegram photo upload to gallery

## v1.112.0 - 2026-12-04 (minor)
- feat: telegram /repo sends repo ZIP

## v1.111.0 - 2026-12-04 (minor)
- feat: telegram /doc sends files instead of drive link

## v1.110.0 - 2026-12-04 (minor)
- feat: telegram /doc (documents from vault worker)

## v1.109.2 - 2026-12-04 (patch)
- fix: telegram countdown removes one dot every 3s

## v1.109.1 - 2026-12-04 (patch)
- fix: telegram messages auto-delete after 30s

## v1.109.0 - 2026-12-04 (minor)
- feat: telegram /card and /addcard (encrypted cards)

## v1.108.3 - 2026-12-03 (patch)
- fix: build number from releases feed

## v1.108.2 - 2026-12-03 (patch)
- fix: show build number in /apk caption

## v1.108.1 - 2026-12-03 (patch)
- fix: /apk direct download, show error reason

## v1.108.0 - 2026-12-03 (minor)
- feat: telegram /apk sends latest Voice-Sender APK

## v1.107.2 - 2026-12-03 (patch)
- fix: extension matches service names by word so X (Twitter) matches x.com

## v1.107.1 - 2026-12-03 (patch)
- fix: match short sender name X for twitter code lookup

## v1.107.0 - 2026-12-03 (minor)
- feat: service-wise Gmail mapping for telegram codes, live watch only mapped Gmail

## v1.106.0 - 2026-12-03 (minor)
- feat: treat Meta as Facebook for service code lookup

## v1.105.1 - 2026-12-03 (patch)
- fix: telegram service code never scans all Gmail accounts when service is not mapped

## v1.105.0 - 2026-12-03 (minor)
- feat: telegram service code scans only the Gmail accounts mapped to that service

## v1.104.0 - 2026-12-02 (minor)
- feat: extension asks for a Gmail when no email hint, scans only that one

## v1.103.1 - 2026-12-02 (patch)
- fix: telegram delete countdown looks like 2FA bar

## v1.103.0 - 2026-12-02 (minor)
- feat: live delete countdown on auto-deleting telegram messages

## v1.102.0 - 2026-12-02 (minor)
- feat: auto-delete telegram extension ZIP messages after 2 minutes

## v1.101.0 - 2026-12-02 (minor)
- feat: telegram /extension menu with latest ZIPs of 2 extra extensions

## v1.100.11 - 2026-12-02 (patch)
- fix: remove THREAT BLOCKED badge from dashboard HUD background

## v1.100.10 - 2026-12-02 (patch)
- fix: remove moving scanline from dashboard HUD background

## v1.100.9 - 2026-12-02 (patch)
- fix: remove radar from dashboard HUD background

## v1.100.8 - 2026-11-30 (patch)
- fix: extension code boxes stay on one line and shrink with length

## v1.100.7 - 2026-11-30 (patch)
- fix: match Meta emails to facebook.com in extension

## v1.100.6 - 2026-11-30 (patch)
- fix: recognize Meta 'get back into your account' code emails

## v1.100.5 - 2026-11-30 (patch)
- fix: home card catch-up polls every 2 seconds

## v1.100.4 - 2026-11-30 (patch)
- fix: home cards catch up with recent codes

## v1.100.3 - 2026-11-30 (patch)
- fix: avatar ring square, dashed line orbits only on pinned cards

## v1.100.2 - 2026-11-30 (patch)
- fix: remove corner brackets from OTP cards

## v1.100.1 - 2026-11-30 (patch)
- fix: avatar ring now square, tight fit, dot orbits border

## v1.100.0 - 2026-11-30 (minor)
- feat: extension fills codes inside iframes and shadow DOM

## v1.99.0 - 2026-11-30 (minor)
- feat: extension picks the right 2FA account by page text

## v1.98.0 - 2026-11-30 (minor)
- feat: extension version follows app VERSION

## v1.97.1 - 2026-11-30 (patch)
- test: tiny extension change to trigger update banner

## v1.97.0 - 2026-11-30 (minor)
- feat: one-click extension update (folder pick once)

## v1.96.2 - 2026-11-30 (patch)
- fix: ignore CSP nonce in update check

## v1.96.1 - 2026-11-30 (patch)
- fix: card background turned cyan after CSS cleanup

## v1.96.0 - 2026-11-28 (minor)
- feat: extension shows update banner when new build is available

## v1.95.0 - 2026-11-28 (minor)
- feat: extension toolbar icon with lock/unlock overlay

## v1.94.0 - 2026-11-28 (minor)
- feat: telegram /extension command sends extension zip

## v1.93.0 - 2026-11-28 (minor)
- feat: extension toolbar badge dot for lock status

## v1.92.0 - 2026-11-28 (minor)
- feat: extension animations, login eye, favicon, light theme

## v1.91.0 - 2026-11-28 (minor)
- feat: extension icons and lock status dot

## v1.90.0 - 2026-11-28 (minor)
- feat: extension code shown in digital digit boxes

## v1.89.1 - 2026-11-28 (patch)
- fix: remove inline handlers for CSP

## v1.89.0 - 2026-11-28 (minor)
- feat: enforce CSP (nonce), remove inline onload

## v1.88.0 - 2026-11-28 (minor)
- feat: CSP report-only with nonce

## v1.87.0 - 2026-11-28 (minor)
- feat: security headers (HSTS, nosniff, referrer, frame-ancestors)

## v1.86.0 - 2026-11-28 (minor)
- feat: Telegram Mini App (menu button + /app)

## v1.85.0 - 2026-11-28 (minor)
- feat: free keyword-based Telegram code request (no API)

## v1.84.0 - 2026-11-28 (minor)
- feat: Telegram natural-language code request (Claude)

## v1.83.0 - 2026-11-28 (minor)
- feat: OTP flood alert

## v1.82.0 - 2026-11-28 (minor)
- feat: account health score on cards

## v1.81.0 - 2026-11-28 (minor)
- feat: foreign country login alert

## v1.80.0 - 2026-11-28 (minor)
- feat: new device login alert

## v1.79.3 - 2026-11-28 (patch)
- chore: remove unused CSS (old HUD backgrounds, palette)

## v1.79.2 - 2026-11-28 (patch)
- fix: make OTP code boxes stand out with brighter teal background

## v1.79.1 - 2026-11-28 (patch)
- fix: flush logs and log watched account count

## v1.79.0 - 2026-11-28 (minor)
- feat: watch all Gmail accounts live, not only pinned

## v1.78.0 - 2026-11-28 (minor)
- feat: home shows only accounts with a live code (2 min)

## v1.77.0 - 2026-11-28 (minor)
- feat: replace fake HUD text with live status lines

## v1.76.1 - 2026-11-28 (patch)
- style: shrink status rack, lock ring and 2FA chip

## v1.76.0 - 2026-11-28 (minor)
- feat: replace decorative SEC chip with live 2FA key count

## v1.75.0 - 2026-11-28 (minor)
- feat: replace decorative rack with live status panel

## v1.74.0 - 2026-11-28 (minor)
- feat: replace 87% ring with live auto-lock countdown

## v1.73.1 - 2026-11-27 (patch)
- fix: phone-size HUD background (shield no longer cut off)

## v1.73.0 - 2026-11-27 (minor)
- feat: animate HUD decorations on home page cards

## v1.72.0 - 2026-11-27 (minor)
- feat: animate HUD decorations only on pinned account cards

## v1.71.1 - 2026-11-27 (patch)
- perf: make HUD card decorations static

## v1.71.0 - 2026-11-27 (minor)
- feat: shield pulse + signal bars on account cards (replaces radar)

## v1.70.1 - 2026-11-27 (patch)
- fix: HUD card background layer size

## v1.70.0 - 2026-11-27 (minor)
- feat: HUD-style animated account cards (dark theme)

## v1.69.0 - 2026-11-27 (minor)
- feat: HUD style sidebar (numbers, node line, status box)

## v1.68.0 - 2026-11-27 (minor)
- feat: animated security tech dashboard background

## v1.67.2 - 2026-11-27 (patch)
- fix: new shield and fingerprint animated background

## v1.67.1 - 2026-11-27 (patch)
- fix: make snowflake pattern smaller and add more of them

## v1.67.0 - 2026-11-27 (minor)
- feat: snowflake card background

## v1.66.0 - 2026-11-27 (minor)
- feat: HUD dashboard background

## v1.65.0 - 2026-11-27 (minor)
- feat: neon snowflake dashboard background

## v1.64.0 - 2026-11-27 (minor)
- feat: rainbow core dashboard background

## v1.63.1 - 2026-11-18 (patch)
- Update app.py

## v1.63.0 - 2026-11-18 (minor)
- feat: extension popup does nothing on pages without a code box

## v1.62.0 - 2026-11-18 (minor)
- feat: bind extension token to device key

## v1.61.2 - 2026-11-18 (patch)
- fix: include icons in extension zip download

## v1.61.1 - 2026-11-18 (patch)
- fix: extension skips expired email code on autofill

## v1.61.0 - 2026-11-18 (minor)
- feat: extension icon from app icon

## v1.60.4 - 2026-11-18 (patch)
- fix: extension auto-fill never scans all Gmail when email unknown

## v1.60.3 - 2026-11-18 (patch)
- fix: extension detects 'sent to email' on page, scans only that Gmail

## v1.60.2 - 2026-11-18 (patch)
- fix: extension page-wise code type (2FA only / Gmail only)

## v1.60.1 - 2026-11-18 (patch)
- fix: signed-out device gets expired event on live stream within ~5s

## v1.60.0 - 2026-11-18 (minor)
- feat: telegram /lock command to sign out all devices

## v1.59.0 - 2026-11-18 (minor)
- feat: telegram /devices command with sign-out buttons

## v1.58.1 - 2026-11-18 (patch)
- chore: remove unused code (dead palette, unused constants, old ring css)

## v1.58.0 - 2026-11-14 (minor)
- feat(ui): add Tonir tag next to OTP Inbox brand

## v1.57.2 - 2026-11-11 (patch)
- chore: remove dead login background CSS

## v1.57.1 - 2026-11-11 (patch)
- fix: remove box line around login button

## v1.57.0 - 2026-11-11 (minor)
- feat: new login background images (desktop + phone)

## v1.56.5 - 2026-11-11 (patch)
- Delete static/bg-jungle.webp

## v1.56.4 - 2026-11-11 (patch)
- Delete static/bg-jungle-m.webp

## v1.56.3 - 2026-11-11 (patch)
- Delete static/Bioluminescent Mushroom Forest Path.png

## v1.56.2 - 2026-11-11 (patch)
- Delete static/Bioluminescent Mushroom Forest at Night.png

## v1.56.1 - 2026-11-11 (patch)
- Add files via upload

## v1.56.0 - 2026-11-11 (minor)
- feat: jungle photo login background with glass card

## v1.55.2 - 2026-11-11 (patch)
- Add files via upload

## v1.55.1 - 2026-11-11 (patch)
- fix: login page keep only dotted circuit lines

## v1.55.0 - 2026-11-11 (minor)
- feat: login circuit lines on left and right sides

## v1.54.0 - 2026-11-11 (minor)
- feat: login lines white comet pulses

## v1.53.2 - 2026-11-11 (patch)
- style: login lines stop short of card with end dots

## v1.53.1 - 2026-11-11 (patch)
- style: thinner, fewer login lines

## v1.53.0 - 2026-11-11 (minor)
- feat: remove login pins, wandering electric lines

## v1.52.0 - 2026-11-11 (minor)
- feat: login page electric current on circuit lines

## v1.51.0 - 2026-11-11 (minor)
- feat: login pins each get one bending line

## v1.50.0 - 2026-11-11 (minor)
- feat: login circuit background 160 thin lines

## v1.49.0 - 2026-11-11 (minor)
- feat: login circuit background 14 -> 30 lines

## v1.48.1 - 2026-11-11 (patch)
- fix: merge login inner box into outer frame

## v1.48.0 - 2026-11-11 (minor)
- feat: circuit-chip style login page

## v1.47.4 - 2026-11-11 (patch)
- fix: login swipe only to the left

## v1.47.3 - 2026-11-11 (patch)
- fix: login swipe only to the right, longer drag needed

## v1.47.2 - 2026-11-11 (patch)
- fix: login swipe needs a longer drag

## v1.47.1 - 2026-11-11 (patch)
- fix: login swipe works with mouse drag, button slides

## v1.47.0 - 2026-11-11 (minor)
- feat: login swipe to reveal master password

## v1.46.0 - 2026-11-11 (minor)
- feat: stronger phishing link warning with link check panel

## v1.45.0 - 2026-11-11 (minor)
- feat: active devices list with sign out

## v1.44.0 - 2026-11-10 (minor)
- feat: telegram 2fa expired message gets New code button

## v1.43.1 - 2026-11-08 (patch)
- fix: telegram code age shows hours/days for old codes

## v1.43.0 - 2026-11-08 (minor)
- feat: faster extension autofill, avoid near-expiry 2FA codes

## v1.42.0 - 2026-11-08 (minor)
- feat: telegram command menu (code, 2fa)

## v1.41.0 - 2026-11-08 (minor)
- feat: telegram /2fa asks Gmail 2FA or Service 2FA first

## v1.40.0 - 2026-11-08 (minor)
- feat: live countdown for telegram 2FA code

## v1.39.0 - 2026-11-08 (minor)
- feat: telegram /2fa command for 2FA codes

## v1.38.1 - 2026-11-08 (patch)
- fix: show OS and browser name in login alert for desktop

## v1.38.0 - 2026-11-07 (minor)
- feat: Telegram /code shows tap buttons for each Gmail

## v1.37.0 - 2026-11-07 (minor)
- feat: clear clipboard 30s after copying a code

## v1.36.0 - 2026-11-07 (minor)
- feat: show Inbox / Spam label in Telegram code messages

## v1.35.0 - 2026-11-07 (minor)
- feat: weekly encrypted auto backup sent to Telegram

## v1.34.0 - 2026-11-07 (minor)
- feat: Telegram alert when a Gmail App Password stops working

## v1.33.0 - 2026-11-07 (minor)
- feat: Telegram /code command to get latest code

## v1.32.2 - 2026-11-07 (patch)
- fix: count login lock per real client IP

## v1.32.1 - 2026-11-07 (patch)
- fix: show real IP and phone model in login alert

## v1.32.0 - 2026-11-07 (minor)
- feat: Telegram alert on login, wrong password and lockout

## v1.31.0 - 2026-11-07 (minor)
- feat: show Login button only when password is typed

## v1.30.1 - 2026-11-07 (patch)
- fix: watch Spam folder with IDLE so spam codes arrive instantly

## v1.30.0 - 2026-11-07 (minor)
- feat: auto-delete Telegram code messages after 2 minutes

## v1.29.2 - 2026-11-07 (patch)
- chore: add Telegram debug logs

## v1.29.1 - 2026-11-07 (patch)
- perf: reuse Telegram connection and log send time

## v1.29.0 - 2026-11-07 (minor)
- feat: Telegram bot notification for new codes

## v1.28.0 - 2026-11-07 (minor)
- feat: backup codes for Gmail 2FA cards

## v1.27.0 - 2026-11-07 (minor)
- feat: 2FA service backup codes (encrypted)

## v1.26.0 - 2026-11-07 (minor)
- feat: gmail account groups (tag, filter)

## v1.25.3 - 2026-11-05 (patch)
- fix: faster extension unlock and show loading state

## v1.25.2 - 2026-11-05 (patch)
- fix: extension shows only the Google account being signed in

## v1.25.1 - 2026-11-05 (patch)
- fix: extension shows Gmail Authenticator codes on Google pages

## v1.25.0 - 2026-11-05 (minor)
- feat: SMS OTP page via webhook

## v1.24.0 - 2026-11-05 (minor)
- feat: extension manual refresh button, remove Gmail auto-polling

## v1.23.0 - 2026-11-05 (minor)
- feat: extension instant 2FA rollover + auto-refresh email code

## v1.22.0 - 2026-11-05 (minor)
- feat: extension 24-hour login token (popup unlock + lock button)

## v1.21.0 - 2026-11-05 (minor)
- feat: browser extension to copy or auto-fill the latest code

## v1.20.3 - 2026-11-05 (patch)
- fix: git bash push test

## v1.20.2 - 2026-11-04 (patch)
- fix: card refresh always leaves 2FA view

## v1.20.1 - 2026-11-04 (patch)
- fix: refresh with a new code leaves 2FA view automatically

## v1.20.0 - 2026-11-04 (minor)
- feat: blinking light on cards with a new code

## v1.19.16 - 2026-11-04 (patch)
- fix: 2FA shield button only highlights when on

## v1.19.15 - 2026-11-04 (patch)
- fix: keep wait timer inside the hourglass button

## v1.19.14 - 2026-11-03 (patch)
- fix: faster 2FA reveal (prefetch on hover/touch, request before re-re…

## v1.19.13 - 2026-11-03 (patch)
- fix: 2FA code rollover timing (exact ms remaining, next-code prefetch…

## v1.19.12 - 2026-11-03 (patch)
- fix: 2FA icon - revert wait-for-server change so the card reacts instantly again

## v1.19.11 - 2026-11-03 (patch)
- fix: 2FA cards - repaint timer bars right after re-render so old cards do not lag

## v1.19.10 - 2026-11-03 (patch)
- fix: 2FA icon - skip the three-dot loading view, show the code directly

## v1.19.9 - 2026-11-03 (patch)
- fix: phone account cards - smaller action icons and Gmail text so address fits

## v1.19.8 - 2026-11-03 (patch)
- fix: change accounts search placeholder to 'Search Gmail address...'

## v1.19.7 - 2026-11-03 (patch)
- fix: show shield icon instead of letter avatar in 2FA mode

## v1.19.6 - 2026-11-03 (patch)
- chore: restore .gitignore

## v1.19.5 - 2026-11-03 (patch)
- fix: always show Gmail address on OTP cards (css)

## v1.19.4 - 2026-11-03 (patch)
- Delete gmail-address-on-cards.patch

## v1.19.3 - 2026-11-03 (patch)
- Add files via upload

## v1.19.2 - 2026-11-03 (patch)
- Update app.py

## v1.19.1 - 2026-11-03 (patch)
- Fix Gmail address placement in OTP card

## v1.19.0 - 2026-11-03 (minor)
- Fix truncated Gmail address in OTP card header

## v1.18.0 - 2026-11-03 (minor)
- Move Gmail address into OTP card header and remove excess space

## v1.17.0 - 2026-11-03 (minor)
- Move compact account actions to the top-right of OTP cards

## v1.16.0 - 2026-11-03 (minor)
- Polish OTP cards with a smaller, cleaner layout

## v1.15.0 - 2026-11-03 (minor)
- Make OTP cards compact on mobile and desktop

## v1.14.0 - 2026-11-03 (minor)
- Redesign OTP cards to match reference screenshots

## v1.13.1 - 2026-11-03 (patch)
- perf(ui): open 2FA Services instantly (no "Loading..." flash)

## v1.13.0 - 2026-11-03 (minor)
- feat(ui): remove Quick find; test notification moves to Settings

## v1.12.0 - 2026-11-03 (minor)
- feat(ui): move toolbar buttons into Settings; short blinking "Live" b…

## v1.11.0 - 2026-11-03 (minor)
- feat(ui): Settings as a page, Add Account on Accounts page, remove Lo…

## v1.10.0 - 2026-11-02 (minor)
- feat(ui): Accounts and 2FA Services open as in-app pages, not popups

## v1.9.0 - 2026-11-02 (minor)
- feat(ui): separate Accounts and 2FA Services nav; drop duplicate top …

## v1.8.0 - 2026-11-02 (minor)
- feat(ui): hide top mail/gear buttons on phone; settings opens as bott…

## v1.7.0 - 2026-11-02 (minor)
- feat(ui): Midnight mobile-app redesign with desktop sidebar layout

## v1.6.11 - 2026-11-02 (patch)
- Update app.py

## v1.6.10 - 2026-11-02 (patch)
- Update app.py

## v1.6.9 - 2026-11-02 (patch)
- Update app.py

## v1.6.8 - 2026-11-02 (patch)
- Update app.py

## v1.6.7 - 2026-11-02 (patch)
- Update app.py

## v1.6.6 - 2026-11-02 (patch)
- Update app.py

## v1.6.5 - 2026-10-31 (patch)
- Fix Spam OTP detection in on-demand watcher

## v1.6.4 - 2026-10-31 (patch)
- Fix on-demand OTP watch for Inbox and Spam

## v1.6.3 - 2026-10-31 (patch)
- Update app.css

## v1.6.2 - 2026-10-31 (patch)
- Update app.js

## v1.6.1 - 2026-10-31 (patch)
- Remove dead code (unused functions, route, markup and CSS)

## v1.6.0 - 2026-10-31 (minor)
- Show app version + auto version bump on merge; untrack stray __pycache__

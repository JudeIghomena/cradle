# Demo labels

FDA drug labels (US prescribing information) downloaded from DailyMed, the National Library of Medicine's label service, on 2026-12-12. Labels on DailyMed are public domain. Each file is the PDF DailyMed serves for the set id below; the labeler is a repackager of the FDA approved generic label.

| File | Drug | Labeler | DailyMed set id | Pages |
|---|---|---|---|---|
| metformin.pdf | Metformin hydrochloride tablets | A-S Medication Solutions | 59743092-bae1-4725-ac4b-c8a8b0a81c1e | 23 |
| lisinopril.pdf | Lisinopril tablets | Coupler LLC | 266e6bc3-2465-e2e3-e063-6394a90a7adb | 23 |
| atorvastatin.pdf | Atorvastatin calcium tablets, film coated | Coupler LLC | 261b6b9c-b85e-2fc1-e063-6294a90a258a | 37 |
| sertraline.pdf | Sertraline hydrochloride tablets, film coated | Coupler LLC | bc1abb84-4160-1aee-e053-2995a90af27c | 43 |
| warfarin.pdf | Warfarin sodium tablets | Coupler LLC | 26b8e43e-1a87-6655-e063-6394a90a1eaf | 33 |

Source page for any file: https://dailymed.nlm.nih.gov/dailymed/drugInfo.cfm?setid=SET_ID

Why these five: dosing tables (metformin renal dosing, warfarin INR), a boxed warning on every label, many drug interactions (warfarin, atorvastatin), and a suicidality warning (sertraline) that exercises the safety path. Used by the chunking tests (Phase 2.2), the retrieval eval (2.8) and as the shared demo library on staging.

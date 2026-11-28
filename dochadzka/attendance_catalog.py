"""Shared Slovak attendance reasons for HR, employee self service and QR terminal.

A physical exit is NOT an HR approval or an automatic wage entitlement.
Keep one canonical registry to prevent divergent dropdowns.
"""
ABSENCES = (
 ("vacation","Dovolenka"),
 ("doctor","Lekár – vlastné vyšetrenie"),
 ("accompany","Sprevádzanie k lekárovi"),
 ("doctor_unpaid","Lekár – neplatené"),
 ("accompany_unpaid","Sprevádzanie – neplatené"),
 ("blood_donation","Darovanie krvi"),
 ("service_errand","Služobné dôvody / vybavovanie"),
 ("business_trip","Služobná cesta"),
 ("training","Školenie a vzdelávanie"),
 ("ocr","OČR"),
 ("sick","PN"),
 ("paid_leave","Iné platené voľno"),
 ("unpaid","Neplatené voľno"),
 ("wedding","Svadba"),
 ("funeral","Pohreb"),
 ("maternity","Materská dovolenka"),
 ("paternity","Otcovská dovolenka"),
 ("parental","Rodičovská dovolenka"),
 ("home_office","Home office"),
 ("other","Iný dôvod"),
)
ABSENCE_LABELS=dict(ABSENCES)
ABSENCE_KINDS=frozenset(ABSENCE_LABELS)
# Voluntary QR transitions; continuous multiday absences still require
# the normal document/HR workflow.
QR_REASONS = (
 ("work","Práca – bežný príchod alebo odchod"),
 ("lunch","Obed / prestávka"),
 ("doctor",ABSENCE_LABELS["doctor"]),
 ("accompany",ABSENCE_LABELS["accompany"]),
 ("doctor_unpaid",ABSENCE_LABELS["doctor_unpaid"]),
 ("accompany_unpaid",ABSENCE_LABELS["accompany_unpaid"]),
 ("blood_donation",ABSENCE_LABELS["blood_donation"]),
 ("service_errand",ABSENCE_LABELS["service_errand"]),
 ("business_trip",ABSENCE_LABELS["business_trip"]),
 ("training",ABSENCE_LABELS["training"]),
 ("ocr",ABSENCE_LABELS["ocr"]),
 ("sick",ABSENCE_LABELS["sick"]),
 ("vacation",ABSENCE_LABELS["vacation"]),
 ("paid_leave",ABSENCE_LABELS["paid_leave"]),
 ("unpaid",ABSENCE_LABELS["unpaid"]),
 ("wedding",ABSENCE_LABELS["wedding"]),
 ("funeral",ABSENCE_LABELS["funeral"]),
 ("other",ABSENCE_LABELS["other"]),
)
QR_LABELS=dict(QR_REASONS)
QR_REASONS_SET=frozenset(QR_LABELS)
CREDITED_ABSENCE_KINDS=frozenset((
 "vacation","doctor","accompany","blood_donation","service_errand",
 "business_trip","training","paid_leave","wedding","funeral"
))
def public_catalog():
    return {
      "absences":[{"code":code,"label":label} for code,label in ABSENCES],
      "qr_reasons":[{"code":code,"label":label,"requires_review":code not in ("work","lunch")} for code,label in QR_REASONS],
      "qr_expiry_seconds":30,
      "note":"QR zaznamená fyzický prechod. Mzdové uznanie podľa schválených neprítomností a pravidiel HR, nie podľa samotného QR.",
    }

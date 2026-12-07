"""The categories every email is sorted into, and how they line up with Apple Mail's."""

CATEGORIES = (
    "urgent", "important", "personal", "school", "work",
    "receipts", "promo", "junk", "suspicious",
)

CATEGORY_HELP = {
    "urgent": "Needs you now: a decision or portal update from a college you applied to, an "
              "application problem or deadline, or a VIP personally asking/telling you something",
    "important": "Should see today, but not worth an alarm (goes in the twice-daily digest)",
    "personal": "From a real person, not time-sensitive",
    "school": "From your high school or classes: teachers, assignments, school notices",
    "work": "From your job: schedules, shift reminders, payroll",
    "receipts": "Orders, receipts, shipping, account and security notices",
    "promo": "Marketing, newsletters, college recruitment, social media notifications",
    "junk": "Spam or worthless",
    "suspicious": "Pretends to be someone it isn't: fake college or boss, phishing",
}

# What actually happens to an email: pushed to your phone, listed in the digest, or filed.
TIER = {
    "urgent": "alert", "suspicious": "alert",
    "important": "digest",
    "personal": "file", "school": "file", "work": "file",
    "receipts": "file", "promo": "file", "junk": "file",
}

# Apple Mail's on-device categories (not visible over IMAP; labeled by hand, iCloud only).
APPLE_CATEGORIES = ("primary", "transactions", "updates", "promotions")

# Coarse buckets so our categories and Apple's can be compared like for like.
BUCKET = {
    "urgent": "primary", "important": "primary", "personal": "primary",
    "school": "primary", "work": "primary", "suspicious": "primary",
    "receipts": "transactions",
    "promo": "low", "junk": "low",
}
APPLE_BUCKET = {
    "primary": "primary", "transactions": "transactions",
    "updates": "low", "promotions": "low",
}

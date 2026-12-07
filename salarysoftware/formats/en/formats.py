# Project-wide date convention: day first, month second, year last.
# Keep both display and input formats explicit because Django's en-us
# defaults otherwise use a month-first date order in the admin.
DATE_FORMAT = 'd/m/Y'
SHORT_DATE_FORMAT = 'd/m/Y'
DATETIME_FORMAT = 'd/m/Y H:i:s'
SHORT_DATETIME_FORMAT = 'd/m/Y H:i'

DATE_INPUT_FORMATS = [
    '%d/%m/%Y',
]

"""Display formats for the app and Django admin. Keep ISO inputs compatible."""
from django.conf.locale.en import formats as english

DATE_FORMAT = SHORT_DATE_FORMAT = MONTH_DAY_FORMAT = "d M, Y"
DATETIME_FORMAT = SHORT_DATETIME_FORMAT = "d M, Y H:i T"
DATE_INPUT_FORMATS = ["%d %b, %Y", *english.DATE_INPUT_FORMATS]
DATETIME_INPUT_FORMATS = ["%d %b, %Y %H:%M", "%d %b, %Y %H:%M:%S", *english.DATETIME_INPUT_FORMATS]

"""Stable fragments of application log messages and guidance for office staff."""

KNOWN_WARNINGS = {
    "Could not connect to FileMaker": {
        "explain": "The data server couldn't reach FileMaker.\nCheck FileMaker is open and sharing is switched on.",
        "docs": "troubleshooting/filemaker-odbc",
    },
    "unixodbc is installed instead of libiodbc": {
        "explain": "The Mac may be using the wrong database driver.\nAsk for help checking the FileMaker driver.",
    },
    "Could not access WooCommerce API": {
        "explain": "The data server couldn't reach the shop.\nCheck the website opens and ask someone to check the shop settings.",
    },
    "Could not update variation prices for": {
        "explain": "Some prices couldn't be updated.\nCheck the prices on the website before trying again.",
    },
    "No updates described in reponse to wcapi batch post": {
        "explain": "The shop didn't confirm the stock changes.\nCheck the affected products before sending the changes again.",
    },
    "WC api did not respond": {
        "explain": "The shop didn't respond.\nCheck the internet connection and whether the website is running.",
    },
    "Skipping batches with no WC product/variation id": {
        "explain": "Some batches have no matching shop product.\nCheck the product links in FileMaker.",
    },
    "current_batch not found for": {
        "explain": "A stock correction is missing its current batch.\nCheck which batch is active in FileMaker.",
    },
    "do not have WooCommerce 'large' variation IDs": {
        "explain": "Some large pack sizes weren't updated.\nCheck their shop links in FileMaker.",
    },
}

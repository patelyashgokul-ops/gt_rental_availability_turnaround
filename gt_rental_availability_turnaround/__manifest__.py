{
    "name": "Rental Availability & Turnaround",
    "version": "20.0.2.0.0",
    "category": "Supply Chain/Inventory",
    "author": "Golok Technology",
    "support": "patelyash.gokul@gmail.com",
    "license": "OPL-1",
    "price": 129,
    "currency": "USD",
    "summary": "Register serialized rental equipment and configure preparation policies",
    "description": "Manage equipment identity, warehouse locations, elapsed preparation times and reusable inspection templates.",
    "depends": ["mail", "product", "stock", "sale_stock"],
    "data": [
        "security/groups.xml",
        "security/ir.access.csv",
        "data/sequence.xml",
        "views/rental.xml",
        "views/booking.xml",
    ],
    "application": True,
    "installable": True,
    "auto_install": False,
}


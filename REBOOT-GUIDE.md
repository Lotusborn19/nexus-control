# NEXUS CONTROL: reboot card

## Phone just turned on?
Do nothing. It starts by itself about 15 seconds after boot.
Open **Termux** and type:

    nexus open

The console opens in Chrome, already connected.

## You shut it down with `nexus stop`?
Open **Termux** and type:

    nexus open

That's it: it starts everything and opens the console.

## Want the crypto bot or the store agent too?
They never start by themselves (on purpose).

    nexus nyx          crypto bot, paper money
    nexus commerce     Shopify agent (demo store until set up)

## Something wrong?

| You see | Type |
|---|---|
| Red "failed" line | `nexus logs` |
| App says offline | `nexus restart` then `nexus open` |
| Nothing after a reboot | open the Termux:Boot app once; set Termux battery to Unrestricted |

## Turn it all off

    nexus stop

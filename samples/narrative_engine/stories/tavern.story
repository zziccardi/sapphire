# samples/narrative_engine/stories/tavern.story
# The Sunken Tower — a branching tavern mystery showcasing soft wrapping,
# hard line breaks, scoped @local vs. world variables, and gated choices.

@init gold = 10
@init reputation = 0
@init has_key = false
@init has_lantern = false
@init traveler_name = "Rowan"

=== tavern_entry ===
@local mood = "guarded"
Narrator: The lantern flickers as you push open the oak door—rain
hammers the cobbles outside, and hearth smoke curls along the rafters.

Innkeeper: Evening, {traveler_name}. Looking for a room, or information?
? [reputation >= 2] -> Innkeeper: Wait... I recognize that silver crest.
  Drinks are on the house tonight.
* "Ask about the sunken tower." -> tower_rumor
* "Slide 5 gold across the bar." [gold >= 5] -> bribe_keeper
* "Buy a storm lantern (4 gold)." [gold >= 4 && !has_lantern] -> buy_lantern
* "Leave quietly into the rain." -> exit_tavern

=== buy_lantern ===
@set gold = gold - 4
@set has_lantern = true
@local mood = "brisk"
Innkeeper: Brass-cased and oil-full. It'll hold through a gale.\
Keep the wick trimmed low near the sea caves.
Narrator: You tuck the warm lantern beneath your cloak ({gold} gold left).
-> tavern_entry

=== bribe_keeper ===
@set gold = gold - 5
@set reputation = reputation + 3
@local mood = "friendly"
Innkeeper: Now you're speaking my language. Take this cellar key—the
  harbor tunnel opens straight onto the tide-flats.
@set has_key = true
-> tower_rumor

=== tower_rumor ===
@local mood = "hushed"
Innkeeper: The tide drops at midnight. Never step onto the causeway
without a light, or the bell-buoy fog will turn you round.
? [has_key == true && reputation >= 2] -> Narrator: The iron key feels
  heavy in your pocket, humming faintly with salt air.
* "Head to the tide-flats with the key." [has_key == true] -> cellar_ending
* "Brave the causeway by lantern light." [has_lantern == true] -> lantern_ending
* "Return to the bar." -> tavern_entry
* "Step back out into the storm." -> exit_tavern

=== cellar_ending ===
@local mood = "triumphant"
Narrator: Using the innkeeper's iron key, you unbolt the sea-gate beneath
the tavern. Beyond the iron bars, the sunken tower's spire gleams wet in
the moonlight—and the vault awaits.
-> END

=== lantern_ending ===
@local mood = "resolute"
Narrator: Holding the brass lantern high, you follow the gleaming
causeway stones toward the half-submerged spire as midnight bells toll.
-> END

=== exit_tavern ===
@local mood = "quiet"
Narrator: You pull your hood up and step back onto the slick cobbles.
  Some mysteries are better left beneath the tide.
-> END

"""Label vocabularies for content analysis. Extend with [analyze] species_extra / scenes_extra."""

from __future__ import annotations

# species -> group. Zero-shot CLIP picks the best match for each detected animal crop.
SPECIES: dict[str, str] = {}

_GROUPS = {
    "bird": """bald eagle, golden eagle, red-tailed hawk, osprey, falcon, owl, great horned owl, hummingbird,
        pigeon, mourning dove, crow, raven, magpie, blue jay, Steller's jay, robin, sparrow, finch, warbler,
        woodpecker, cardinal, oriole, swallow, starling, parrot, peacock, wild turkey, quail, chicken, rooster,
        duck, mallard, goose, Canada goose, swan, heron, great blue heron, egret, crane, flamingo, stork,
        pelican, cormorant, seagull, tern, puffin, sandpiper, plover, albatross, penguin, vulture, kingfisher""",
    "mammal": """brown bear, grizzly bear, black bear, polar bear, moose, elk, deer, mule deer, caribou,
        mountain goat, bighorn sheep, Dall sheep, bison, wolf, coyote, red fox, raccoon, skunk, squirrel,
        chipmunk, ground squirrel, marmot, beaver, rabbit, hare, bat, mouse, opossum, porcupine, mountain lion,
        bobcat, lynx, sea otter, river otter, harbor seal, sea lion, walrus, humpback whale, orca, dolphin,
        elephant, giraffe, zebra, lion, tiger, leopard, cheetah, monkey, gorilla, kangaroo, camel, llama""",
    "pet": "dog, puppy, cat, kitten, hamster, guinea pig, pet rabbit, goldfish",
    "farm animal": "horse, pony, donkey, cow, bull, calf, sheep, lamb, goat, pig, alpaca",
    "insect": """honey bee, bumblebee, wasp, dragonfly, damselfly, butterfly, monarch butterfly, moth, ladybug,
        beetle, grasshopper, praying mantis, ant, fly, mosquito, caterpillar, cicada""",
    "arachnid": "spider, jumping spider, scorpion",
    "reptile": "lizard, gecko, iguana, snake, rattlesnake, turtle, tortoise, sea turtle, alligator, crocodile",
    "amphibian": "frog, toad, salamander, newt",
    "sea life": """fish, salmon, trout, koi, shark, ray, jellyfish, starfish, sea anemone, crab, lobster,
        octopus, sea urchin, snail, slug""",
}
for _group, _names in _GROUPS.items():
    for _name in _names.replace("\n", " ").split(","):
        if _name.strip():
            SPECIES[_name.strip()] = _group

SCENES: list[str] = [
    "mountain landscape", "lake", "river", "waterfall", "beach", "ocean waves", "coastline cliffs", "forest",
    "redwood forest", "desert", "canyon", "snowy landscape", "glacier", "meadow with flowers", "farm fields",
    "night sky with stars", "milky way", "aurora", "moon", "sunset", "sunrise", "fog and mist", "storm clouds",
    "city skyline", "city street", "architecture", "bridge", "interior of a home", "restaurant food",
    "macro close-up", "flowers", "sports game", "basketball game", "concert stage", "festival celebration",
    "Indian festival with lights", "fireworks", "portrait of a person", "group of people", "children playing",
    "wildlife", "pet at home", "birds in flight", "cars", "airplane", "boat", "road trip highway",
]

# Things detectors mistake for animals. If CLIP prefers one of these for a crop, the detection is dropped.
NOT_ANIMALS = ["flower", "flower bud", "leaves", "plant", "tree branch", "tree bark", "rock", "stone", "driftwood",
               "a person", "a statue", "a stuffed toy", "a painting", "food", "a building", "a car", "a boat",
               "clouds", "water", "snow", "a shadow", "a sign"]

# Open-vocabulary detector queries: broad on purpose, species come from CLIP afterwards.
ANIMAL_QUERIES = ["a bird", "a mammal", "an insect", "a reptile", "an amphibian", "a fish", "a spider",
                  "a dog", "a cat", "a horse", "a bear", "a deer", "a whale", "a seal",
                  "a sea creature", "an octopus"]

# COCO classes from the person detector that are animals.
COCO_ANIMALS = {"bird", "cat", "dog", "horse", "sheep", "cow", "elephant", "bear", "zebra", "giraffe"}

SPECIES_TEMPLATES = ["a photo of a {}.", "a wildlife photo of a {}.", "a close-up photo of a {}."]
SCENE_TEMPLATES = ["a photo of {}.", "a photograph showing {}."]

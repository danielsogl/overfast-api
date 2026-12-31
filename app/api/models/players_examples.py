"""Some API result examples, mainly used in the exposed documentation"""

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pydantic.config import JsonDict


CareerStatsExample: JsonDict = {
    "all-heroes": [
        {
            "category": "best",
            "label": "Best",
            "stats": [
                {
                    "key": "eliminations_most_in_game",
                    "label": "Eliminations - Most in Game",
                    "value": 22,
                },
                {
                    "key": "final_blows_most_in_game",
                    "label": "Final Blows - Most in Game",
                    "value": 10,
                },
            ],
        },
        {
            "category": "average",
            "label": "Average",
            "stats": [
                {
                    "key": "hero_damage_done_avg_per_10_min",
                    "label": "Hero Damage Done - Avg per 10 Min",
                    "value": 7289,
                },
                {
                    "key": "deaths_avg_per_10_min",
                    "label": "Deaths - Avg per 10 Min",
                    "value": 6.41,
                },
            ],
        },
    ],
    "ana": [
        {
            "category": "hero_specific",
            "label": "Hero Specific",
            "stats": [
                {
                    "key": "scoped_accuracy_best_in_game",
                    "label": "Scoped Accuracy - Best in Game",
                    "value": 45,
                },
                {"key": "self_healing", "label": "Self Healing", "value": 577},
            ],
        },
        {
            "category": "best",
            "label": "Best",
            "stats": [
                {
                    "key": "eliminations_most_in_life",
                    "label": "Eliminations - Most in Life",
                    "value": 4,
                },
                {
                    "key": "all_damage_done_most_in_life",
                    "label": "All Damage Done - Most in Life",
                    "value": 1349,
                },
            ],
        },
    ],
}


HeroesComparisonsExample: JsonDict = {
    "time_played": {
        "label": "Time Played",
        "values": [
            {"hero": "hanzo", "value": 4786482},
            {"hero": "roadhog", "value": 1642459},
        ],
    },
    "games_won": {
        "label": "Games Won",
        "values": [
            {"hero": "hanzo", "value": 5128},
            {"hero": "roadhog", "value": 1934},
        ],
    },
    "win_percentage": {
        "label": "Win Percentage",
        "values": [
            {"hero": "ramattra", "value": 80},
            {"hero": "symmetra", "value": 62},
        ],
    },
    "weapon_accuracy_best_in_game": {
        "label": "Weapon Accuracy - Best in Game",
        "values": [{"hero": "tracer", "value": 100}, {"hero": "hanzo", "value": 100}],
    },
    "eliminations_per_life": {
        "label": "Eliminations per Life",
        "values": [{"hero": "sigma", "value": 3.86}, {"hero": "moira", "value": 3.78}],
    },
    "kill_streak_best": {
        "label": "Kill Streak - Best",
        "values": [{"hero": "moira", "value": 39}, {"hero": "widowmaker", "value": 35}],
    },
    "multikill_best": {
        "label": "Multikill - Best",
        "values": [{"hero": "reaper", "value": 6}, {"hero": "tracer", "value": 5}],
    },
    "eliminations_avg_per_10_min": {
        "label": "Eliminations - Avg per 10 Min",
        "values": [
            {"hero": "reaper", "value": 23.54},
            {"hero": "moira", "value": 23.06},
        ],
    },
    "deaths_avg_per_10_min": {
        "label": "Deaths - Avg per 10 Min",
        "values": [
            {"hero": "doomfist", "value": 10.13},
            {"hero": "winston", "value": 10.02},
        ],
    },
    "final_blows_avg_per_10_min": {
        "label": "Final Blows - Avg per 10 Min",
        "values": [
            {"hero": "reaper", "value": 14.31},
            {"hero": "roadhog", "value": 14.2},
        ],
    },
    "solo_kills_avg_per_10_min": {
        "label": "Solo Kills - Avg per 10 Min",
        "values": [
            {"hero": "widowmaker", "value": 6.22},
            {"hero": "tracer", "value": 4.43},
        ],
    },
    "objective_kills_avg_per_10_min": {
        "label": "Objective Kills - Avg per 10 Min",
        "values": [{"hero": "moira", "value": 9.33}, {"hero": "mei", "value": 9.04}],
    },
    "objective_time_avg_per_10_min": {
        "label": "Objective Time - Avg per 10 Min",
        "values": [
            {"hero": "junker-queen", "value": 123},
            {"hero": "wrecking-ball", "value": 115},
        ],
    },
    "hero_damage_done_avg_per_10_min": {
        "label": "Hero Damage Done - Avg per 10 Min",
        "values": [
            {"hero": "bastion", "value": 10336},
            {"hero": "junkrat", "value": 9669},
        ],
    },
    "healing_done_avg_per_10_min": {
        "label": "Healing Done - Avg per 10 Min",
        "values": [
            {"hero": "baptiste", "value": 7936},
            {"hero": "lucio", "value": 7724},
        ],
    },
}


PlayerStatsSummaryExample: JsonDict = {
    "general": {
        "games_played": 12702,
        "games_won": 6548,
        "games_lost": 6154,
        "time_played": 5868683,
        "winrate": 51.55,
        "kda": 3.03,
        "total": {
            "eliminations": 169772,
            "assists": 42909,
            "deaths": 70289,
            "damage": 76430370,
            "healing": 23455121,
        },
        "average": {
            "eliminations": 17.36,
            "assists": 4.39,
            "deaths": 7.19,
            "damage": 7814.06,
            "healing": 2398.0,
        },
    },
    "roles": {
        "tank": {
            "games_played": 6711,
            "games_won": 3501,
            "games_lost": 3210,
            "time_played": 3073570,
            "winrate": 52.17,
            "kda": 3.01,
            "total": {
                "eliminations": 92979,
                "assists": 14550,
                "deaths": 35725,
                "damage": 43014278,
                "healing": 0,
            },
            "average": {
                "eliminations": 18.15,
                "assists": 2.84,
                "deaths": 6.97,
                "damage": 8396.93,
                "healing": 0.0,
            },
        },
        "damage": {
            "games_played": 1713,
            "games_won": 886,
            "games_lost": 827,
            "time_played": 805197,
            "winrate": 51.72,
            "kda": 2.71,
            "total": {
                "eliminations": 28947,
                "assists": 88,
                "deaths": 10704,
                "damage": 15170355,
                "healing": 321291,
            },
            "average": {
                "eliminations": 21.57,
                "assists": 0.07,
                "deaths": 7.98,
                "damage": 11304.33,
                "healing": 239.41,
            },
        },
        "support": {
            "games_played": 4278,
            "games_won": 2161,
            "games_lost": 2117,
            "time_played": 1989916,
            "winrate": 50.51,
            "kda": 3.19,
            "total": {
                "eliminations": 47846,
                "assists": 28271,
                "deaths": 23860,
                "damage": 18245737,
                "healing": 23133830,
            },
            "average": {
                "eliminations": 14.43,
                "assists": 8.52,
                "deaths": 7.19,
                "damage": 5501.46,
                "healing": 6975.32,
            },
        },
    },
    "heroes": {
        "ana": {
            "games_played": 1211,
            "games_won": 565,
            "games_lost": 646,
            "time_played": 567415,
            "winrate": 46.66,
            "kda": 2.42,
            "total": {
                "eliminations": 9585,
                "assists": 7238,
                "deaths": 6949,
                "damage": 3322683,
                "healing": 6429989,
            },
            "average": {
                "eliminations": 10.14,
                "assists": 7.65,
                "deaths": 7.35,
                "damage": 3513.5,
                "healing": 6799.24,
            },
        },
        "ashe": {
            "games_played": 2,
            "games_won": 1,
            "games_lost": 1,
            "time_played": 950,
            "winrate": 50.0,
            "kda": 2.29,
            "total": {
                "eliminations": 32,
                "assists": 0,
                "deaths": 14,
                "damage": 13873,
                "healing": 0,
            },
            "average": {
                "eliminations": 20.21,
                "assists": 0.0,
                "deaths": 8.84,
                "damage": 8761.89,
                "healing": 0.0,
            },
        },
    },
}


PlayerCareerStatsExample: JsonDict = {
    "all-heroes": {
        "assists": {
            "assists": 35,
            "healing_done": 12703,
            "defensive_assists": 29,
            "offensive_assists": 21,
        },
        "average": {
            "hero_damage_done_avg_per_10_min": 7289,
            "deaths_avg_per_10_min": 6.41,
            "eliminations_avg_per_10_min": 10.9,
            "assists_avg_per_10_min": 7.48,
            "healing_done_avg_per_10_min": 2715,
            "objective_kills_avg_per_10_min": 4.7,
            "objective_time_avg_per_10_min": 89,
            "final_blows_avg_per_10_min": 3.85,
            "objective_contest_time_avg_per_10_min": 50,
        },
        "best": {
            "eliminations_most_in_game": 22,
            "final_blows_most_in_game": 10,
            "all_damage_done_most_in_game": 25326,
            "healing_done_most_in_game": 8196,
            "defensive_assists_most_in_game": 15,
            "offensive_assists_most_in_game": 11,
            "objective_kills_most_in_game": 7,
            "objective_time_most_in_game": 281,
            "multikill_best": 3,
            "solo_kills_most_in_game": 10,
            "time_spent_on_fire_most_in_game": 88,
            "environmental_kills_most_in_game": 1,
            "kill_streak_best": 7,
            "hero_damage_done_most_in_game": 17735,
            "barrier_damage_done_most_in_game": 7544,
            "assists_most_in_game": 16,
            "objective_contest_time_most_in_game": 155,
        },
        "combat": {
            "damage_done": 34098,
            "hero_damage_done": 34098,
            "deaths": 30,
            "eliminations": 51,
            "objective_kills": 22,
            "final_blows": 18,
            "objective_time": 418,
            "multikills": 1,
            "environmental_kills": 1,
            "objective_contest_time": 233,
        },
        "game": {
            "time_played": 2807,
            "games_played": 5,
            "games_won": 1,
            "games_lost": 4,
            "hero_wins": 1,
        },
    },
    "ana": {
        "assists": {
            "offensive_assists": 18,
            "offensive_assists_most_in_game": 11,
            "defensive_assists": 29,
            "defensive_assists_most_in_game": 15,
            "healing_done": 12216,
            "healing_done_most_in_game": 8196,
            "assists": 32,
            "defensive_assists_avg_per_10_min": 20.32,
            "offensive_assists_avg_per_10_min": 12.61,
        },
        "average": {
            "healing_done_avg_per_10_min": 8560,
            "deaths_avg_per_10_min": 5.61,
            "eliminations_avg_per_10_min": 9.11,
            "hero_damage_done_avg_per_10_min": 2645,
            "assists_avg_per_10_min": 22.42,
            "objective_time_avg_per_10_min": 64,
            "all_damage_done_avg_per_10_min": 3235,
            "eliminations_per_life": 1.63,
            "objective_kills_avg_per_10_min": 4.91,
            "obj_contest_time_avg_per_10_min": 36,
            "final_blows_avg_per_10_min": 2.1,
        },
        "best": {
            "eliminations_most_in_life": 4,
            "all_damage_done_most_in_life": 1349,
            "weapon_accuracy_best_in_game": 19,
            "kill_streak_best": 4,
            "all_damage_done_most_in_game": 2978,
            "eliminations_most_in_game": 7,
            "final_blows_most_in_game": 3,
            "objective_kills_most_in_game": 4,
            "objective_time_most_in_game": 51,
            "hero_damage_done_most_in_game": 2291,
            "hero_damage_done_most_in_life": 1194,
            "assists_most_in_game": 16,
            "obj_contest_time_most_in_game": 46,
        },
        "combat": {
            "eliminations": 13,
            "deaths": 8,
            "final_blows": 3,
            "all_damage_done": 4616,
            "objective_kills": 7,
            "objective_time": 91,
            "hero_damage_done": 3774,
            "obj_contest_time": 51,
            "weapon_accuracy": 18,
        },
        "game": {
            "time_played": 856,
            "games_played": 2,
            "games_won": 1,
            "hero_wins": 1,
            "win_percentage": 50,
            "games_lost": 1,
        },
        "hero_specific": {
            "scoped_accuracy_best_in_game": 45,
            "self_healing": 577,
            "self_healing_most_in_game": 300,
            "enemies_slept": 4,
            "nano_boost_assists": 8,
            "unscoped_accuracy_best_in_game": 55,
            "enemies_slept_most_in_game": 3,
            "nano_boost_assists_most_in_game": 7,
            "biotic_grenade_kills": 9,
            "damage_amplified": 862,
            "damage_amplified_most_in_game": 741,
            "healing_amplified": 647,
            "healing_amplified_most_in_game": 411,
            "nano_boost_assists_avg_per_10_min": 5.61,
            "healing_amplified_avg_per_10_min": 453,
            "biotic_grenade_kills_avg_per_10_min": 6.31,
            "enemies_slept_avg_per_10_min": 2.8,
            "unscoped_accuracy": 52,
            "scoped_accuracy": 44,
            "self_healing_avg_per_10_min": 404,
            "damage_amplified_avg_per_10_min": 604,
        },
    },
}

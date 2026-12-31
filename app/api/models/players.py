"""Set of pydantic models used for Players API routes"""

from typing import Any

from pydantic import (
    AnyHttpUrl,
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    StrictFloat,
    StrictInt,
    create_model,
)

from app.api.models.players_examples import (
    CareerStatsExample,
    HeroesComparisonsExample,
    PlayerCareerStatsExample,
    PlayerStatsSummaryExample,
)
from app.domain.enums import (
    CareerStatCategory,
    CompetitiveDivision,
    HeroKey,
)
from app.domain.utils.helpers import get_hero_name, key_to_label


# Player search
class PlayerShort(BaseModel):
    player_id: str = Field(
        ...,
        title="Player unique identifier",
        description="Identifier of the player, BattleTag if found, else Blizzard hexadecimal ID",
        examples=[
            "TeKrop-2217",
            "e651af82ba3ccafcbfa120%7C41daffa5861594b6cd5a6c27dc961232",
        ],
    )
    name: str = Field(
        ...,
        description="Player nickname displayed in the game",
        examples=["TeKrop"],
    )
    avatar: HttpUrl | None = Field(
        None,
        description="URL of the player's avatar. Can be null if couldn't retrieve any",
        examples=[
            "https://d15f34w2p8l1cc.cloudfront.net/overwatch/daeddd96e58a2150afa6ffc3c5503ae7f96afc2e22899210d444f45dee508c6c.png",
        ],
    )
    namecard: HttpUrl | None = Field(
        None,
        description="URL of the player's namecard (or banner) if any",
        examples=[
            "https://d15f34w2p8l1cc.cloudfront.net/overwatch/55d8c21e9d8b14942c26c4028059b6cd3b4e2fea40a139821ecee73a0005126f.png",
        ],
    )
    title: str | None = Field(
        ...,
        description="Title of the player if any",
        examples=["Bytefixer"],
    )
    career_url: AnyHttpUrl = Field(
        ...,
        title="Career URL",
        description="Player's career OverFast API URL (Get player career data)",
        examples=[
            "https://api.mercy-stats.app/players/TeKrop-2217",
            "https://api.mercy-stats.app/players/e651af82ba3ccafcbfa120%7C41daffa5861594b6cd5a6c27dc961232",
        ],
    )
    blizzard_id: str = Field(
        ...,
        title="Blizzard ID",
        description="Blizzard unique identifier of the player (hexadecimal)",
        examples=["c65b8798bc61d6ffbba120%7Ccfe9dd77a4382165e2b920bdcc035949"],
    )
    last_updated_at: int | None = Field(
        None,
        title="Timestamp",
        description=(
            "Last time the player profile was updated on Blizzard (timestamp). "
            "Can be null if couldn't retrieve any"
        ),
        examples=[1704209332],
    )
    is_public: bool | None = Field(
        None,
        title="Is public",
        description="Whether or not the player profile is public",
        examples=[True],
    )


class PlayerSearchResult(BaseModel):
    total: int = Field(..., description="Total number of results", examples=[42], ge=0)
    results: list[PlayerShort] = Field(..., description="List of players found")
    battletag_found: bool | None = Field(
        None,
        description=(
            "Whether the account named by a full BattleTag was found. If false, the "
            "results are other players with the same name. Null when the search was "
            "for a name only, or when Blizzard did not answer the lookup."
        ),
        examples=[True],
    )


# Player career
class PlayerCompetitiveRank(BaseModel):
    division: CompetitiveDivision = Field(
        ...,
        description="Division of the rank",
        examples=["diamond"],
    )
    tier: int = Field(
        ...,
        description="Tier inside the division, lower is better",
        examples=[3],
        ge=1,
        le=5,
    )
    role_icon: HttpUrl = Field(
        ...,
        description="URL the role icon",
        examples=[
            "https://static.playoverwatch.com/img/pages/career/icons/role/tank-f64702b684.svg#icon",
        ],
    )
    rank_icon: HttpUrl = Field(
        ...,
        description="URL of the division icon associated with the player rank",
        examples=[
            "https://static.playoverwatch.com/img/pages/career/icons/rank/Rank_MasterTier-7d3b85ba0d.png",
        ],
    )
    tier_icon: HttpUrl = Field(
        ...,
        description="URL of the tier icon associated with the player rank",
        examples=[
            "https://static.playoverwatch.com/img/pages/career/icons/rank/TierDivision_3-1de89374e2.png",
        ],
    )


class PlatformCompetitiveRanksContainer(BaseModel):
    season: int | None = Field(
        ...,
        description=(
            "Last competitive season played by the player. Can be 0 on Blizzard "
            "data for some reason, but can't explain what it means."
        ),
        examples=[3],
        ge=0,
    )
    tank: PlayerCompetitiveRank | None = Field(..., description="Tank role details")
    damage: PlayerCompetitiveRank | None = Field(..., description="Damage role details")
    support: PlayerCompetitiveRank | None = Field(
        ..., description="Support role details"
    )
    open: PlayerCompetitiveRank | None = Field(
        ..., description="Open Queue role details"
    )


class PlayerCompetitiveRanksContainer(BaseModel):
    pc: PlatformCompetitiveRanksContainer | None = Field(
        ...,
        description=(
            "Competitive ranks for PC and last season played on it. "
            "If the player doesn't play on this platform, it's null."
        ),
    )
    console: PlatformCompetitiveRanksContainer | None = Field(
        ...,
        description=(
            "Competitive ranks for console and last season played on it. "
            "If the player doesn't play on this platform, it's null."
        ),
    )


class PlayerEndorsement(BaseModel):
    level: int = Field(
        ...,
        description="Player Endorsement level. 0 if no information found.",
        examples=[3],
        ge=0,
        le=5,
    )
    frame: HttpUrl = Field(
        ...,
        description="URL of the endorsement frame corresponding to the level",
        examples=[
            "https://static.playoverwatch.com/img/pages/career/icons/endorsement/3-8ccb5f0aef.svg#icon",
        ],
    )


class HeroStat(BaseModel):
    hero: HeroKey = Field(...)
    value: StrictInt | StrictFloat = Field(
        ...,
        description=(
            "Value of the statistic for the given hero. Duration values are in seconds."
        ),
    )


class HeroesStats(BaseModel):
    label: str = Field(..., description="Label of the hero statistic")
    values: list[HeroStat] = Field(
        ...,
        description=(
            "List of values of this statistic for each heroes. "
            "All heroes may not be included in the list."
        ),
        min_length=1,
    )


class PlayerSummary(BaseModel):
    username: str = Field(
        ...,
        description="Username of the player",
        examples=["TeKrop"],
    )
    avatar: HttpUrl | None = Field(
        None,
        description="URL of the player's avatar. Can be null if couldn't retrieve any",
        examples=[
            "https://d15f34w2p8l1cc.cloudfront.net/overwatch/daeddd96e58a2150afa6ffc3c5503ae7f96afc2e22899210d444f45dee508c6c.png",
        ],
    )
    namecard: HttpUrl | None = Field(
        None,
        description="URL of the player's namecard (or banner) if any",
        examples=[
            "https://d15f34w2p8l1cc.cloudfront.net/overwatch/55d8c21e9d8b14942c26c4028059b6cd3b4e2fea40a139821ecee73a0005126f.png",
        ],
    )
    title: str | None = Field(
        ...,
        description="Title of the player if any",
        examples=["Bytefixer"],
    )
    endorsement: PlayerEndorsement | None = Field(
        ...,
        description="Player endorsement details",
    )
    competitive: PlayerCompetitiveRanksContainer | None = Field(
        ...,
        description=(
            "Competitive ranking in the last season played by the player "
            "in different roles depending on the platform. If the career is private "
            "or if the player doesn't play competitive at all, it's null."
        ),
    )
    last_updated_at: int | None = Field(
        None,
        title="Timestamp",
        description=(
            "Last time the player profile was updated on Blizzard (timestamp). "
            "Can be null if couldn't retrieve any"
        ),
        examples=[1704209332],
    )


class PlayerSummaryError(BaseModel):
    status_code: int = Field(
        ...,
        description=(
            "HTTP status code the single-player route would have returned for "
            "this player (404 unknown player, 500 internal error, 503 Blizzard "
            "rate limit, 504 Blizzard unavailable)."
        ),
        examples=[404, 500, 503, 504],
    )
    message: str | dict[str, Any] = Field(
        ...,
        description=(
            "Error payload, identical to the ``error`` value of the "
            "single-player route. Usually a string ; for an unknown player it "
            "is the enhanced object described by the 404 model (retry_after, "
            "next_check_at, check_count)."
        ),
        examples=[
            "Player not found",
            {
                "error": "Player not found",
                "retry_after": 600,
                "next_check_at": 1739634000,
                "check_count": 1,
            },
        ],
    )


class PlayerSummaryResult(BaseModel):
    player_id: str = Field(
        ...,
        description="Requested player identifier, echoed back unchanged",
        examples=["TeKrop-2217"],
    )
    summary: PlayerSummary | None = Field(
        ...,
        description=(
            "Player summary, or null when the player couldn't be retrieved "
            "or is still pending (see ``pending``)"
        ),
    )
    error: PlayerSummaryError | None = Field(
        ...,
        description=(
            "Reason this player couldn't be retrieved, null on success or while pending"
        ),
    )
    pending: bool = Field(
        False,
        description=(
            "True when this player's fetch was still in flight when the "
            "batch's time budget elapsed. Both ``summary`` and ``error`` are "
            "null in that case : nothing failed, the fetch simply kept "
            "running in the background past the response — it will populate "
            "storage and the cache, so retrying this id shortly usually "
            "returns a result without paying the Blizzard round-trip again."
        ),
        examples=[False],
    )


class PlayerSummaries(BaseModel):
    results: list[PlayerSummaryResult] = Field(
        ...,
        description=(
            "One entry per requested (de-duplicated) player identifier, in the "
            "order they were requested. On a normal entry, exactly one of "
            "``summary`` and ``error`` is set. On an entry still in flight "
            "when the batch's time budget elapsed, both are null and "
            "``pending`` is true instead."
        ),
        min_length=1,
    )


class HeroesComparisons(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": HeroesComparisonsExample})

    time_played: HeroesStats | None = Field(
        ...,
        description="Total time played for each hero (integer in seconds)",
    )
    games_won: HeroesStats | None = Field(
        ...,
        description="Number of games won for each hero (integer)",
    )
    win_percentage: HeroesStats | None = Field(
        ...,
        description="Winrate percentage for each hero (integer between 0 and 100)",
    )
    weapon_accuracy_best_in_game: HeroesStats | None = Field(
        ...,
        description="Best weapon accuracy in game for each hero (integer percent between 0 and 100)",
    )
    eliminations_per_life: HeroesStats | None = Field(
        ...,
        description="Eliminations per life for each hero (float)",
    )
    kill_streak_best: HeroesStats | None = Field(
        ...,
        description="Best kill streak in game for each hero (integer)",
    )
    multikill_best: HeroesStats | None = Field(
        ...,
        description="Best multikills statistic for each hero (integer)",
    )
    eliminations_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average eliminations per 10 minutes for each hero (float)",
    )
    deaths_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average deaths per 10 minutes for each hero (float)",
    )
    final_blows_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average final blows per 10 minutes for each hero (float)",
    )
    solo_kills_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average solo kills per 10 minutes for each hero (float)",
    )
    objective_kills_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average objective kills per 10 minutes for each hero (float)",
    )
    objective_time_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average objective time per 10 minutes for each hero in seconds (integer)",
    )
    hero_damage_done_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average damage done per 10 minutes for each hero (integer)",
    )
    healing_done_avg_per_10_min: HeroesStats | None = Field(
        ...,
        description="Average healing done per 10 minutes for each hero (integer)",
    )


class SingleCareerStat(BaseModel):
    key: str = Field(..., description="Statistic key")
    label: str = Field(..., description="Statistic label")
    value: StrictInt | StrictFloat = Field(..., description="Statistic value")


class HeroCareerStats(BaseModel):
    category: CareerStatCategory = Field(..., description="Stat category key")
    label: str = Field(..., description="Label of the stat category")
    stats: list[SingleCareerStat] = Field(
        ...,
        description="List of statistics associated with the category",
        min_length=1,
    )


CareerStats = create_model(  # ty: ignore[no-matching-overload]
    "CareerStats",
    __config__=ConfigDict(json_schema_extra={"example": CareerStatsExample}),
    all_heroes=(
        list[HeroCareerStats] | None,
        Field(
            None,
            description="Total of statistics for all heroes",
            alias="all-heroes",
            min_length=1,
        ),
    ),
    **{
        hero_key.name.lower(): (
            list[HeroCareerStats] | None,
            Field(
                None,
                description=f"Career statistics for {get_hero_name(hero_key)}",
                alias=hero_key.value,
                min_length=1,
            ),
        )
        for hero_key in HeroKey
    },
)


class PlayerGamemodeStats(BaseModel):
    heroes_comparisons: HeroesComparisons = Field(
        ...,
        description=(
            "List of general statistics on which heroes are compared for the player : "
            "total time played, number of games won, weapon accuracy, number of "
            "eliminations per life, etc.). Note that all heroes may not be included "
            "in every statistic objects."
        ),
    )
    career_stats: CareerStats = Field(
        ...,
        description=(
            "List of career statistics for every hero the player played :"
            " best statistics (most in game), combat (damage, kills, etc.), average "
            "(per 10 minutes), match awards (cards), hero specific, etc.)"
        ),
    )


class PlayerPlatformStats(BaseModel):
    quickplay: PlayerGamemodeStats | None = Field(
        ...,
        description=(
            "Quickplay statistics about heroes. "
            "If the player doesn't have stats for this gamemode, it's null."
        ),
    )
    competitive: PlayerGamemodeStats | None = Field(
        ...,
        description=(
            "Competitive statistics about heroes in the last season played by the player. "
            "If the player doesn't have stats for this gamemode, it's null."
        ),
    )


class PlayerStats(BaseModel):
    pc: PlayerPlatformStats | None = Field(
        ...,
        description=(
            "Player statistics on PC. "
            "If the player doesn't play on this platform, it's null."
        ),
    )
    console: PlayerPlatformStats | None = Field(
        ...,
        description=(
            "Player statistics on console. "
            "If the player doesn't play on this platform, it's null."
        ),
    )


class Player(BaseModel):
    summary: PlayerSummary = Field(
        ...,
        description="Player summary (avatar, endorsement, competitive ranks, etc.)",
    )
    stats: PlayerStats | None = Field(
        ...,
        description=(
            "Player statistics (heroes comparisons, career stats, etc.). "
            "If the player career is private or has no stat at all, it's null."
        ),
    )


# Player stats summary
class TotalStatsSummary(BaseModel):
    eliminations: int = Field(..., description="Total number of eliminations", ge=0)
    assists: int = Field(..., description="Total number of assists", ge=0)
    deaths: int = Field(..., description="Total number of deaths", ge=0)
    damage: int = Field(..., description="Total damage done", ge=0)
    healing: int = Field(..., description="Total healing done", ge=0)


class AverageStatsSummary(BaseModel):
    eliminations: float = Field(
        ...,
        description="Average eliminations per 10 minutes",
        ge=0.0,
    )
    assists: float = Field(..., description="Average assists per 10 minutes", ge=0.0)
    deaths: float = Field(..., description="Average deaths per 10 minutes", ge=0.0)
    damage: float = Field(..., description="Average damage done per 10 minutes", ge=0.0)
    healing: float = Field(
        ...,
        description="Average healing done per 10 minutes",
        ge=0.0,
    )


class StatsSummary(BaseModel):
    games_played: int = Field(..., description="Number of games played", ge=0)
    games_won: int = Field(..., description="Number of games won", ge=0)
    games_lost: int = Field(..., description="Number of games lost", ge=0)
    time_played: int = Field(..., description="Time played (in seconds)", ge=0)
    winrate: float = Field(..., description="Winrate (in percent)", ge=0.0, le=100.0)
    kda: float = Field(..., description="Kill / Death / Assist ratio", ge=0.0)
    total: TotalStatsSummary = Field(
        ...,
        description=(
            "Total values for generic stats : eliminations, assists, "
            "deaths, damage, healing"
        ),
    )
    average: AverageStatsSummary = Field(
        ...,
        description=(
            "Average values per 10 minutes for generic stats : eliminations, "
            "assists, deaths, damage, healing"
        ),
    )


class PlayerRolesStats(BaseModel):
    tank: StatsSummary | None = Field(
        None,
        description=(
            "Stats summary of all tank heroes played by the player. "
            "Not defined if he never played this role."
        ),
    )
    damage: StatsSummary | None = Field(
        None,
        description=(
            "Stats summary of all damage heroes played by the player. "
            "Not defined if he never played this role."
        ),
    )
    support: StatsSummary | None = Field(
        None,
        description=(
            "Stats summary of all support heroes played by the player. "
            "Not defined if he never played this role."
        ),
    )


PlayerHeroesStats = create_model(  # ty: ignore[no-matching-overload]
    "PlayerHeroesStats",
    **{
        hero_key.name.lower(): (
            StatsSummary | None,
            Field(
                None,
                description=(
                    f"Stats summary for {get_hero_name(hero_key)}. "
                    "Not defined if he never played the hero."
                ),
                alias=hero_key.value,
            ),
        )
        for hero_key in HeroKey
    },
)


class PlayerStatsSummary(BaseModel):
    model_config = ConfigDict(json_schema_extra={"example": PlayerStatsSummaryExample})

    general: StatsSummary | None = Field(
        None,
        description="Sum of the stats of all the heroes played by the player",
    )
    roles: PlayerRolesStats | None = Field(
        None,
        description=(
            "Sum of the stats of all the heroes played by the player, regrouped by roles"
        ),
    )
    heroes: PlayerHeroesStats | None = Field(
        None,
        description="Stats of all the heroes played by the player",
    )


# Player career stats
HeroPlayerCareerStats = create_model(  # ty: ignore[no-matching-overload]
    "HeroPlayerCareerStats",
    **{
        stat_category.name.lower(): (
            dict[str, StrictInt | StrictFloat] | None,
            Field(
                None,
                description=(
                    f'Statistics for "{key_to_label(stat_category.value)}" category'
                ),
                alias=stat_category.value,
            ),
        )
        for stat_category in CareerStatCategory
    },
)


PlayerCareerStats = create_model(  # ty: ignore[no-matching-overload]
    "PlayerCareerStats",
    __config__=ConfigDict(json_schema_extra={"example": PlayerCareerStatsExample}),
    all_heroes=(
        HeroPlayerCareerStats | None,
        Field(
            None,
            description="Total of statistics for all heroes",
            alias="all-heroes",
        ),
    ),
    **{
        hero_key.name.lower(): (
            HeroPlayerCareerStats | None,
            Field(
                None,
                description=f"Career statistics for {get_hero_name(hero_key)}",
                alias=hero_key.value,
            ),
        )
        for hero_key in HeroKey
    },
)


# Player snapshot history
class SnapshotCompetitiveRank(BaseModel):
    division: CompetitiveDivision = Field(
        ...,
        description="Division of the rank",
        examples=["diamond"],
    )
    tier: int = Field(
        ...,
        description="Tier inside the division, lower is better",
        examples=[3],
        ge=1,
        le=5,
    )


class SnapshotData(BaseModel):
    endorsement: int | None = Field(
        None,
        description="Endorsement level at the time of the snapshot, if any",
        examples=[3],
        ge=0,
        le=5,
    )
    competitive: dict[str, dict[str, SnapshotCompetitiveRank]] = Field(
        ...,
        description=(
            "Competitive ranks at the time of the snapshot, keyed by platform "
            "then by role. Only ranked roles are present. Rank icon URLs are "
            "deliberately not stored : they are static and never differ between "
            "two snapshots of the same rank."
        ),
        examples=[{"pc": {"tank": {"division": "diamond", "tier": 3}}}],
    )
    seasons: dict[str, int] = Field(
        default_factory=dict,
        description=(
            "Competitive season number at the time of the snapshot, keyed by "
            "platform. Blizzard publishes no season calendar, so this is what "
            "lets a later reader attribute a recorded rank to a season. Absent "
            "on rows recorded before this field was added."
        ),
        examples=[{"pc": 18}],
    )
    heroes: dict[str, dict[str, dict[str, dict[str, StrictInt | StrictFloat]]]] = Field(
        ...,
        description=(
            "Cumulative per-hero counters, keyed by platform, then gamemode, "
            "then hero. Each hero carries `time_played` (seconds), `games_won` "
            "and `win_percentage`. These are the only counters on the career "
            "page that accumulate; every other value is an average and cannot "
            "be differenced."
        ),
        examples=[
            {
                "pc": {
                    "competitive": {
                        "ana": {
                            "time_played": 36000,
                            "games_won": 42,
                            "win_percentage": 54,
                        }
                    }
                }
            }
        ],
    )
    general: dict[str, dict[str, dict[str, StrictInt | StrictFloat]]] = Field(
        default_factory=dict,
        description=(
            "Aggregate career totals at the time of the snapshot, keyed by "
            "platform then by gamemode : `games_played`, `games_won`, "
            "`games_lost`, `time_played` (seconds), `winrate` and `kda`. Same "
            "values the `/stats/summary` route computes. `winrate` and `kda` "
            "are ratios, so they are not differenced by `/stats/diff` — they "
            "are recorded for readers that plot a series rather than compare "
            "its ends. A platform or gamemode the player never touched is "
            "absent."
        ),
        examples=[
            {
                "pc": {
                    "competitive": {
                        "games_played": 240,
                        "games_won": 128,
                        "games_lost": 112,
                        "time_played": 604800,
                        "winrate": 53.33,
                        "kda": 2.71,
                    }
                }
            }
        ],
    )


class PlayerSnapshot(BaseModel):
    taken_at: int = Field(
        ...,
        description="Unix timestamp of the moment this snapshot was recorded",
        examples=[1739634000],
        gt=0,
    )
    last_updated_blizzard: int = Field(
        ...,
        description=(
            "Blizzard's own `lastUpdated` stamp for the profile version this "
            "snapshot was taken from. One snapshot is stored per version, so "
            "this value is unique within a player's history."
        ),
        examples=[1739633000],
        gt=0,
    )
    data: SnapshotData = Field(..., description="The recorded profile payload")


class PlayerHistory(BaseModel):
    snapshots: list[PlayerSnapshot] = Field(
        ...,
        description=(
            "Recorded snapshots of the player profile, newest first. Empty when "
            "nothing has been recorded for this player yet."
        ),
    )


class PlayerRankMovement(BaseModel):
    platform: str = Field(
        ...,
        description="Platform the rank belongs to",
        examples=["pc"],
    )
    role: str = Field(
        ...,
        description="Competitive role the rank belongs to",
        examples=["tank"],
    )
    before: SnapshotCompetitiveRank | None = Field(
        ...,
        description="Rank in the older snapshot. Null if the role was unranked then.",
    )
    after: SnapshotCompetitiveRank | None = Field(
        ...,
        description="Rank in the newer snapshot. Null if the role is unranked now.",
    )


class PlayerHeroDiff(BaseModel):
    platform: str = Field(
        ...,
        description="Platform these deltas were played on",
        examples=["pc"],
    )
    gamemode: str = Field(
        ...,
        description="Gamemode these deltas were played in",
        examples=["competitive"],
    )
    hero: str = Field(
        ...,
        description="Key of the hero",
        examples=["ana"],
    )
    time_played: StrictInt | StrictFloat = Field(
        ...,
        description="Seconds played on this hero between the two snapshots",
        examples=[3600],
    )
    games_won: StrictInt | StrictFloat = Field(
        ...,
        description="Games won on this hero between the two snapshots",
        examples=[7],
    )
    win_percentage_before: StrictInt | StrictFloat | None = Field(
        None,
        description="Win percentage in the older snapshot, if it was recorded",
        examples=[52],
    )
    win_percentage_after: StrictInt | StrictFloat | None = Field(
        None,
        description="Win percentage in the newer snapshot, if it was recorded",
        examples=[54],
    )


class PlayerDiffTotals(BaseModel):
    time_played: StrictInt | StrictFloat = Field(
        ...,
        description="Seconds played across all heroes between the two snapshots",
        examples=[7200],
    )
    games_won: StrictInt | StrictFloat = Field(
        ...,
        description="Games won across all heroes between the two snapshots",
        examples=[13],
    )


class PlayerStatsDiff(BaseModel):
    since: int = Field(
        ...,
        description=(
            "Unix timestamp the comparison window starts at. Defaults to 24 "
            "hours before the request."
        ),
        examples=[1739547600],
        gt=0,
    )
    snapshots_compared: int = Field(
        ...,
        description=(
            "Number of snapshots found in the window. Fewer than 2 means there "
            "is nothing to compare yet and every delta below is empty — this is "
            "a normal state for a player we only just started recording, not an "
            "error."
        ),
        examples=[2],
        ge=0,
    )
    compared_from: int | None = Field(
        None,
        description="Unix timestamp of the older snapshot used, if any",
        examples=[1739547900],
    )
    compared_to: int | None = Field(
        None,
        description="Unix timestamp of the newer snapshot used, if any",
        examples=[1739634000],
    )
    ranks: list[PlayerRankMovement] = Field(
        ...,
        description="Platform/role pairs whose rank changed within the window",
    )
    heroes: list[PlayerHeroDiff] = Field(
        ...,
        description=(
            "Per-hero deltas within the window. Only heroes actually played "
            "appear : an all-zero row carries nothing the live endpoints do not."
        ),
    )
    totals: PlayerDiffTotals = Field(
        ...,
        description="Sum of the per-hero deltas above",
    )


class PlayerSessionGames(BaseModel):
    games_played: StrictInt | StrictFloat = Field(
        ...,
        description="Games played across all modes during the session",
        examples=[3],
    )
    games_won: StrictInt | StrictFloat = Field(
        ...,
        description="Games won across all modes during the session",
        examples=[2],
    )
    games_lost: StrictInt | StrictFloat = Field(
        ...,
        description="Games lost across all modes during the session",
        examples=[1],
    )
    time_played: StrictInt | StrictFloat = Field(
        ...,
        description="Seconds played across all modes during the session",
        examples=[2700],
    )


class PlayerSession(BaseModel):
    since: int = Field(
        ...,
        description=(
            "Unix timestamp of the last known state before the session : the "
            "activity below happened some time after this."
        ),
        examples=[1739547600],
        gt=0,
    )
    ended_at: int = Field(
        ...,
        description="Unix timestamp of the last snapshot recorded during the session",
        examples=[1739561200],
        gt=0,
    )
    snapshots: int = Field(
        ...,
        description="Number of recorded profile versions the session spans",
        examples=[3],
        ge=1,
    )
    games: PlayerSessionGames = Field(
        ..., description="Games and time played during the session"
    )
    ranks: list[PlayerRankMovement] = Field(
        ..., description="Platform/role pairs whose rank changed during the session"
    )
    heroes: list[PlayerHeroDiff] = Field(
        ..., description="Per-hero deltas during the session"
    )


class PlayerSessions(BaseModel):
    sessions: list[PlayerSession] = Field(
        ...,
        description=(
            "Inferred play sessions, newest first. A session is inferred from "
            "gaps between recorded profile versions, so its precision depends "
            "on how often this player's profile has been refreshed : a player "
            "who is only requested occasionally gets coarser, merged sessions."
        ),
    )


class PlayerNotFoundError(BaseModel):
    """
    Enhanced 404 error response for unknown players with retry information.

    When a player is not found, the API implements exponential backoff to avoid
    repeatedly checking Blizzard for non-existent players. This response includes
    timing information to help clients implement intelligent retry logic.
    """

    error: str = Field(
        ...,
        description="Error message",
        examples=["Player not found"],
    )
    retry_after: int = Field(
        ...,
        description=(
            "Seconds to wait before retrying this request. "
            "Follows exponential backoff with settings: "
            "base=600s (10min), multiplier=3, max=3600s (1h). "
            "Progression: 600s → 1800s → 3600s (capped). "
            "Resets once the player is found again."
        ),
        examples=[600, 1800, 3600],
        gt=0,
    )
    next_check_at: int = Field(
        ...,
        description=(
            "Unix timestamp indicating when retries will be accepted. "
            "The API does NOT automatically check the player after this time. "
            "Instead, when a user retries after this timestamp, the API will "
            "attempt to fetch fresh data from Blizzard."
        ),
        examples=[1708098000],
        gt=0,
    )
    check_count: int = Field(
        ...,
        description=(
            "Number of times the API has attempted to fetch this player from Blizzard. "
            "Used to calculate exponential backoff delay."
        ),
        examples=[1, 2, 3, 4],
        ge=1,
    )

    model_config = ConfigDict(
        json_schema_extra={
            "example": {
                "error": "Player not found",
                "retry_after": 1800,
                "next_check_at": 1739634000,
                "check_count": 2,
            }
        }
    )

Scriptname skynet_FollowerConsistency extends Quest
{Ensures player followers act consistently with dialogue by preventing vanilla Aggression=1 auto-aggro until provoked or commanded.}

String Property KEY_AGGRO_MODE = "SkyrimNet_FollowerAggroMode" AutoReadOnly
String Property KEY_ORIG_AGGRO = "SkyrimNet_FC_OrigAggro" AutoReadOnly
String Property KEY_ORIG_ASSIST = "SkyrimNet_FC_OrigAssist" AutoReadOnly
String Property KEY_ENGAGE_UNTIL = "SkyrimNet_FC_EngageUntilRT" AutoReadOnly

; Modes:
;   0 = Disabled / Vanilla behavior
;   1 = Defensive (Aggression=0, Assistance=2 — never attacks first during parley, helps if hit or ordered)
;   2 = Strict AI-Only (Aggression=0, Assistance=0 — fights only on explicit LLM/player action)

Int Function GetMode()
    Return StorageUtil.GetIntValue(None, KEY_AGGRO_MODE, 1)
EndFunction

Function SetMode(Int aiMode)
    If aiMode < 0 || aiMode > 2
        aiMode = 1
    EndIf
    StorageUtil.SetIntValue(None, KEY_AGGRO_MODE, aiMode)
    SyncNearbyFollowers()
    If aiMode > 0
        RegisterForSingleUpdate(5.0)
    EndIf
EndFunction

Function Maintenance()
    SkyrimNetApi.RegisterDecorator("skynet_follower_policy", "skynet_FollowerConsistency", "DecoratorPolicy")

    String q = StringUtil.AsChar(34)
    String targetSchema = "{" + q + "target" + q + ":" + q + "string" + q + "}"
    String modeSchema = "{" + q + "mode" + q + ":" + q + "string" + q + "}"

    SkyrimNetApi.RegisterAction( \
        "FollowerHoldFire", \
        "Stand down peacefully alongside {{ player.name }}. Use when negotiating, passing bandits calmly, or holding fire so your actions match your words.", \
        "skynet_FollowerConsistency", "HoldFire_IsEligible", \
        "skynet_FollowerConsistency", "HoldFire_Execute", \
        "", "PAPYRUS", 8, "")

    SkyrimNetApi.RegisterAction( \
        "FollowerEngageTarget", \
        "Attack a specific hostile target when talks collapse, provocation succeeds, or combat is clearly chosen. Specify exact nearby actor name in target.", \
        "skynet_FollowerConsistency", "EngageTarget_IsEligible", \
        "skynet_FollowerConsistency", "EngageTarget_Execute", \
        "", "PAPYRUS", 7, targetSchema)

    SkyrimNetApi.RegisterAction( \
        "SetFollowerCombatPolicy", \
        "Switch companion combat discipline between 'defensive' (never start fights first, defend if struck) and 'strict' (fight only on explicit command).", \
        "skynet_FollowerConsistency", "Policy_IsEligible", \
        "skynet_FollowerConsistency", "Policy_Execute", \
        "", "PAPYRUS", 3, modeSchema)

    SyncNearbyFollowers()
    If GetMode() > 0
        RegisterForSingleUpdate(5.0)
    EndIf
EndFunction

Event OnUpdate()
    If GetMode() > 0
        SyncNearbyFollowers()
        RegisterForSingleUpdate(5.0)
    EndIf
EndEvent

Bool Function IsActiveFollower(Actor akActor)
    If !akActor || akActor == Game.GetPlayer() || akActor.IsDead()
        Return False
    EndIf
    If akActor.IsPlayerTeammate()
        Return True
    EndIf
    Faction cff = Game.GetFormFromFile(0x0005C84E, "Skyrim.esm") as Faction
    If cff && akActor.IsInFaction(cff)
        Return True
    EndIf
    Faction sff = Game.GetFormFromFile(0x000E8B, "SkyrimNet.esp") as Faction
    If sff && akActor.IsInFaction(sff)
        Return True
    EndIf
    Return False
EndFunction

Function SyncActor(Actor akFollower, Int aiMode)
    If !akFollower || akFollower.IsDead()
        Return
    EndIf

    If !StorageUtil.HasFloatValue(akFollower, KEY_ORIG_AGGRO)
        StorageUtil.SetFloatValue(akFollower, KEY_ORIG_AGGRO, akFollower.GetAV("Aggression"))
        StorageUtil.SetFloatValue(akFollower, KEY_ORIG_ASSIST, akFollower.GetAV("Assistance"))
    EndIf

    Float engageUntil = StorageUtil.GetFloatValue(akFollower, KEY_ENGAGE_UNTIL, 0.0)
    If engageUntil > Utility.GetCurrentRealTime()
        Return
    EndIf

    If aiMode == 0
        akFollower.SetAV("Aggression", StorageUtil.GetFloatValue(akFollower, KEY_ORIG_AGGRO, 1.0))
        akFollower.SetAV("Assistance", StorageUtil.GetFloatValue(akFollower, KEY_ORIG_ASSIST, 2.0))
        Return
    EndIf

    If akFollower.GetAV("Aggression") != 0.0
        akFollower.SetAV("Aggression", 0.0)
    EndIf

    Float desiredAssist = 2.0
    If aiMode == 2
        desiredAssist = 0.0
    EndIf
    If akFollower.GetAV("Assistance") != desiredAssist
        akFollower.SetAV("Assistance", desiredAssist)
    EndIf
EndFunction

Function SyncNearbyFollowers()
    Int mode = GetMode()
    Actor[] followers = PO3_SKSEFunctions.GetPlayerFollowers()
    If followers
        Int i = 0
        While i < followers.Length
            Actor f = followers[i]
            If IsActiveFollower(f)
                SyncActor(f, mode)
            EndIf
            i += 1
        EndWhile
    EndIf

    Faction cff = Game.GetFormFromFile(0x0005C84E, "Skyrim.esm") as Faction
    If cff
        Actor[] cffActors = PO3_SKSEFunctions.GetAllActorsInFaction(cff)
        If cffActors
            Int j = 0
            While j < cffActors.Length
                Actor a = cffActors[j]
                If IsActiveFollower(a)
                    SyncActor(a, mode)
                EndIf
                j += 1
            EndWhile
        EndIf
    EndIf
EndFunction

Function HoldFireAll(Actor akPacifiedTarget = None)
    If akPacifiedTarget
        akPacifiedTarget.StopCombat()
        akPacifiedTarget.StopCombatAlarm()
        akPacifiedTarget.SetAV("Aggression", 0.0)
    EndIf

    Actor[] followers = PO3_SKSEFunctions.GetPlayerFollowers()
    If followers
        Int i = 0
        While i < followers.Length
            Actor f = followers[i]
            If f && !f.IsDead()
                StorageUtil.SetFloatValue(f, KEY_ENGAGE_UNTIL, 0.0)
                f.SetAV("Aggression", 0.0)
                f.StopCombat()
                f.StopCombatAlarm()
            EndIf
            i += 1
        EndWhile
    EndIf
EndFunction

String Function DecoratorPolicy(Actor akActor) Global
    Int mode = StorageUtil.GetIntValue(None, "SkyrimNet_FollowerAggroMode", 1)
    If mode == 2
        Return "strict_ai_only: Aggression=0, Assistance=0 (attack only when explicitly ordered via FollowerEngageTarget or AttackTarget)"
    ElseIf mode == 1
        Return "defensive_parley_safe: Aggression=0, Assistance=2 (never attack unprovoked during negotiations; hold fire while talks hold)"
    EndIf
    Return "vanilla"
EndFunction

Bool Function HoldFire_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    If !akActor || akActor.IsDead()
        Return False
    EndIf
    Return akActor.IsPlayerTeammate() || akActor.IsInCombat()
EndFunction

Function HoldFire_Execute(Actor akActor, String contextJson, String paramsJson) Global
    skynet_FollowerConsistency selfRef = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_FollowerConsistency
    If akActor
        StorageUtil.SetFloatValue(akActor, "SkyrimNet_FC_EngageUntilRT", 0.0)
        akActor.SetAV("Aggression", 0.0)
        akActor.StopCombat()
        akActor.StopCombatAlarm()
        SkyrimNetApi.RegisterPersistentEvent(akActor.GetDisplayName() + " holds fire and stands down peacefully.", akActor, Game.GetPlayer())
    EndIf
    If selfRef
        selfRef.HoldFireAll(None)
    EndIf
EndFunction

Bool Function EngageTarget_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    If !akActor || akActor == Game.GetPlayer() || akActor.IsDead()
        Return False
    EndIf
    Return akActor.IsPlayerTeammate()
EndFunction

Function EngageTarget_Execute(Actor akActor, String contextJson, String paramsJson) Global
    If !akActor || akActor.IsDead()
        Return
    EndIf
    String targetName = SkyrimNetApi.GetJsonString(paramsJson, "target", "")
    Actor target = None
    If targetName != ""
        target = SkyrimNetApi.FindActorByName(targetName)
    EndIf
    If !target
        target = Game.GetCurrentCrosshairRef() as Actor
    EndIf
    If target && target != Game.GetPlayer() && !target.IsPlayerTeammate() && !target.IsDead()
        StorageUtil.SetFloatValue(akActor, "SkyrimNet_FC_EngageUntilRT", Utility.GetCurrentRealTime() + 45.0)
        akActor.SetAV("Aggression", 2.0)
        akActor.StartCombat(target)
        SkyrimNetApi.RegisterPersistentEvent(akActor.GetDisplayName() + " engages " + target.GetDisplayName() + " on deliberate command.", akActor, target)
    EndIf
EndFunction

Bool Function Policy_IsEligible(Actor akActor, String contextJson, String paramsJson) Global
    If !akActor
        Return False
    EndIf
    Return akActor.IsPlayerTeammate()
EndFunction

Function Policy_Execute(Actor akActor, String contextJson, String paramsJson) Global
    skynet_FollowerConsistency selfRef = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_FollowerConsistency
    If !selfRef
        Return
    EndIf
    String modeStr = SkyrimNetApi.GetJsonString(paramsJson, "mode", "defensive")
    If modeStr == "strict"
        selfRef.SetMode(2)
        Debug.Notification("Спутники: режим строго по команде ИИ")
    ElseIf modeStr == "vanilla"
        selfRef.SetMode(0)
        Debug.Notification("Спутники: ванильная агрессия")
    Else
        selfRef.SetMode(1)
        Debug.Notification("Спутники: оборонительный режим (держат строй)")
    EndIf
EndFunction

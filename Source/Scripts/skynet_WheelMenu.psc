Scriptname skynet_WheelMenu extends ActiveMagicEffect  

Event OnEffectStart(Actor akTarget, Actor akCaster)
	
    skynet_WheelMenu.DisplayWheel()

EndEvent

;NOTE - this is the function to call from the DLL
; Text input modes (Think, Transform, Direct, Silent) are handled via prefixes in the PrismaUI chat
Function DisplayWheel() global

    ; Build with explicit slot indices (UIWheelMenu has 8 fixed wedges, 0-7).
    ; Slots 0-4 keep the original layout so existing muscle memory holds; slot 5
    ; is the scene-comment action and Open Dashboard sits at slot 6 (past
    ; Utilities) so the new entry doesn't shove the original cluster around.
    UIMenuBase wheelMenu = uiextensions.GetMenu("UIWheelMenu")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 0, "Text Input", "Text Input")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 1, "Think to Self", "Think to Self")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 2, "Auto Roleplay", "Auto Roleplay")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 3, "Toggle Whisper Mode", "Toggle Whisper Mode")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 4, "Utilities", "Utilities Menu")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 5, "Comment on this", "Comment on this")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 6, "Open Dashboard", "Open Dashboard")
    wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 7, "Указать на...", "Указать на...", true)

    int result = wheelMenu.OpenMenu()

    if result == 0
        ; Hold conversation partner look-at before text input
        skynet_ChoiceOverlay co = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_ChoiceOverlay
        If co
            co.OnVoiceActivityDetected(None)
        EndIf
        ; Text input — use prefixes for modes: % Think, ' Transform, ! Direct, /silent Silent
        SkyrimNetApi.TriggerTextInput()
    elseif result == 1
        ; Direct player thought processing
        SkyrimNetApi.TriggerPlayerThought()
    elseif result == 2
        ; Direct player dialogue processing
        SkyrimNetApi.TriggerPlayerDialogue()
    elseif result == 3
        ; Toggle whisper mode
        SkyrimNetApi.TriggerToggleWhisperMode()
    elseif result == 4
        ; Utilities submenu
        skynet_WheelMenu.DisplayUtilities()
    elseif result == 5
        ; Player comments aloud on what the crosshair is pointing at
        skynet_WheelMenu.CommentOnScene()
    elseif result == 6
        ; Toggle the in-game dashboard. Note: UIExtensions menus generally don't
        ; render in VR, so the bindable "Open Dashboard" Papyrus hotkey is the
        ; real VR path — this wheel entry is the convenience path for flatrim.
        SkyrimNetApi.TriggerToggleDashboard()
    elseif result == 7
        ; Pause game and let the player point at a visible NPC or landmark
        skynet_WheelMenu.PointAtEntity()
    endif

EndFunction

; Pauses the game with UIListMenu showing visible NPCs, landmarks, doors, and
; statues from OmniSight so the player can explicitly point at something nearby.
Function PointAtEntity() global

    String raw = SkyLiveSight.GetPointableEntitiesJson()
    If raw == "" || raw == "[]"
        Debug.Notification("Вокруг нет видимых ориентиров или NPC.")
        Return
    EndIf

    Int rawLen = StringUtil.GetLength(raw)
    String[] items = new String[16]
    Int count = 0
    Int pos = StringUtil.Find(raw, "{", 0)

    UIListMenu menu = UIExtensions.GetMenu("UIListMenu", true) as UIListMenu
    menu.ResetMenu()
    menu.AddEntryItem("Указать на (Отмена)", -1, -1, false)

    While pos >= 0 && count < 16
        Int sep = StringUtil.Find(raw, "},{", pos)
        String objJson = ""
        If sep >= 0
            objJson = StringUtil.Substring(raw, pos, sep - pos + 1)
            pos = sep + 2
        Else
            Int closePos = StringUtil.Find(raw, "}]", pos)
            If closePos >= pos
                objJson = StringUtil.Substring(raw, pos, closePos - pos + 1)
            Else
                objJson = StringUtil.Substring(raw, pos, rawLen - pos)
            EndIf
            pos = -1
        EndIf

        String label = SkyrimNetApi.GetJsonString(objJson, "label", "")
        If label != ""
            items[count] = objJson
            menu.AddEntryItem(label, -1, -1, false)
            count += 1
        EndIf
    EndWhile

    If count == 0
        Debug.Notification("Вокруг нет видимых ориентиров или NPC.")
        Return
    EndIf

    menu.OpenMenu(None, None)
    Int choice = menu.GetResultInt()
    If choice < 1 || choice > count
        Return
    EndIf

    String chosenJson = items[choice - 1]
    String chosenLabel = SkyrimNetApi.GetJsonString(chosenJson, "label", "")
    Int chosenFid = SkyrimNetApi.GetJsonInt(chosenJson, "form_id", 0)
    String chosenDesc = "Игрок указывает на: " + chosenLabel + ". Игрок лишь указывает на это жестом и коротко реагирует; он НЕ описывает внешность, одежду или детали объекта вслух."

    Actor targetActor = None
    If chosenFid != 0
        targetActor = Game.GetFormEx(chosenFid) as Actor
    EndIf

    skynet_ChoiceOverlay co = (Game.GetFormFromFile(0x001300, "SkyrimNet.esp") as Quest) as skynet_ChoiceOverlay
    If co
        co.OnVoiceActivityDetected(targetActor)
    EndIf

    SkyrimNetApi.TriggerCaptureCrosshairReleased(0.1)
    Utility.Wait(0.35)

    Actor playerRef = Game.GetPlayer()
    SkyrimNetApi.RegisterShortLivedEvent("point_at_entity", "custom_action", chosenDesc, chosenDesc, 15000, playerRef, targetActor)
    Debug.Notification("Вы указали на: " + chosenLabel)
    SkyrimNetApi.TriggerPlayerDialogue()

EndFunction

; The player stops and comments aloud on what is in front of them. The
; short-lived event is what points the dialogue model at the crosshair target;
; TriggerPlayerDialogue then speaks the line and lets nearby NPCs react to it.
Function CommentOnScene() global

    Actor playerRef = Game.GetPlayer()
    If !playerRef
        Return
    EndIf

    ObjectReference focusRef = Game.GetCurrentCrosshairRef()
    Actor focusActor = None
    String focusName = ""

    If focusRef
        focusActor = focusRef as Actor
        focusName = focusRef.GetDisplayName()
        If focusName == ""
            Form baseForm = focusRef.GetBaseObject()
            If baseForm
                focusName = baseForm.GetName()
            EndIf
        EndIf
    EndIf

    String sceneLine = "The player has stopped and aimed their gaze directly at the object in front of the crosshair."
    If focusName != ""
        If focusActor
            sceneLine = "The player has stopped and is looking directly at " + focusName + "."
        Else
            sceneLine = "The player has stopped and is examining in detail " + focusName + "."
        EndIf
    EndIf

    Location currentLoc = playerRef.GetCurrentLocation()
    If currentLoc
        String locName = currentLoc.GetName()
        If locName != ""
            sceneLine += " Location: " + locName + "."
        EndIf
    EndIf

    sceneLine += " The player wants to comment in detail on what is directly in the crosshair (focusing primarily on that object and its concrete visual details; only occasionally and with lower priority mentioning something else within 2-3 meters around them), aloud, in first person, in character."

    SkyrimNetApi.TriggerCaptureCrosshairReleased(0.1)
    Utility.Wait(2.5)
    SkyrimNetApi.RegisterShortLivedEvent("wheel_scene_comment", "custom_action", sceneLine, sceneLine, 8000, playerRef, focusActor)
    SkyrimNetApi.TriggerPlayerDialogue()

EndFunction

Function DisplayUtilities() global

    string labels = "Go Back,Toggle GameMaster,Toggle NPC Reactions,Toggle Actions,Continue Narration,Toggle Continuous Mode,Interrupt Dialogue"
    string options = "Go Back,Toggle GameMaster,Toggle NPC Reactions,Toggle Actions,Continue Narration,Toggle Continuous Mode,Interrupt Dialogue"

    ; Option 7: White/Blacklist management only if there's a target under the crosshair
    Actor akTarget = GetTargetFromCrosshair()
    If akTarget
        labels += ",White/Blacklist Mgmt"
        options += ",White/Blacklist Mgmt"
    EndIf

    int result = skynet_WheelMenu.MenuWheel(StringUtil.Split(options, ","), StringUtil.Split(labels, ","))

    if result == 0
        skynet_WheelMenu.DisplayWheel()
    elseif result == 1
        ; Toggle GameMaster
        SkyrimNetApi.TriggerToggleGameMaster()
    elseif result == 2
        ; Toggle NPC reactions to world events
        SkyrimNetApi.TriggerToggleWorldEventReactions()
    elseif result == 3
        ; Toggle runtime master switch for NPC actions (embedded + separate-call flows)
        SkyrimNetApi.TriggerToggleActions()
    elseif result == 4
        ; Continue narration
        SkyrimNetApi.TriggerContinueNarration()
    elseif result == 5
        ; Toggle continuous mode
        SkyrimNetApi.TriggerToggleContinuousMode()
    elseif result == 6
        ; Interrupt all ongoing dialogue
        SkyrimNetApi.TriggerInterruptDialogue()
    elseif result == 7
        ; White/Blacklist management submenu
        ; This option only appears if there's a target under the crosshair
        skynet_WheelMenu.DisplayFactionManagement(akTarget)
    endif
EndFunction

Function DisplayFactionManagement(Actor akTarget) global
    Faction ActorWhitelistFaction = Game.GetFormFromFile(0x12DA, "SkyrimNet.esp") as Faction
    Faction ActorBlacklistFaction = Game.GetFormFromFile(0x12DB, "SkyrimNet.esp") as Faction

    UIMenuBase wheelMenu = uiextensions.GetMenu("UIWheelMenu")
    If akTarget.IsInFaction(ActorWhitelistFaction)
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 0, "Actor: Clear", "Remove from Whitelist")
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 1, "Actor: Blacklist", akTarget.GetDisplayName() + " -> Blacklist")
    ElseIf akTarget.IsInFaction(ActorBlacklistFaction)
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 0, "Actor: Clear", "Remove from Blacklist")
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 1, "Actor: Whitelist", akTarget.GetDisplayName() + " -> Whitelist")
    Else
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 0, "Actor: Whitelist", akTarget.GetDisplayName() + " -> Whitelist")
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 1, "Actor: Blacklist", akTarget.GetDisplayName() + " -> Blacklist")
    EndIf

    ;/
    If akTarget.IsInFaction(MemoryWhitelistFaction)
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 4, "Memory: Clear", "Remove from Whitelist")
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 5, "Memory: Blacklist", akTarget.GetDisplayName() + " -> Blacklist")
    ElseIf akTarget.IsInFaction(MemoryBlacklistFaction)
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 4, "Memory: Clear", "Remove from Blacklist")
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 5, "Memory: Whitelist", akTarget.GetDisplayName() + " -> Whitelist")
    Else
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 4, "Memory: Whitelist", akTarget.GetDisplayName() + " -> Whitelist")
        wheelMenu = skynet_WheelMenu.SetWheelEntry(wheelMenu, 5, "Memory: Blacklist", akTarget.GetDisplayName() + " -> Blacklist")
    EndIf
    /;

    int result = wheelMenu.OpenMenu()
    If akTarget.IsInFaction(ActorWhitelistFaction)
        ; Actor is whitelisted
        If result == 0
            akTarget.RemoveFromFaction(ActorWhitelistFaction)
        ElseIf result == 1
            akTarget.RemoveFromFaction(ActorWhitelistFaction)
            akTarget.AddToFaction(ActorBlacklistFaction)
        EndIf
    ElseIf akTarget.IsInFaction(ActorBlacklistFaction)
        ; Actor is blacklisted
        If result == 0
            akTarget.RemoveFromFaction(ActorBlacklistFaction)
        ElseIf result == 1
            akTarget.RemoveFromFaction(ActorBlacklistFaction)
            akTarget.AddToFaction(ActorWhitelistFaction)
        EndIf
    Else
        ; Actor is neither whitelisted nor blacklisted
        If result == 0
            akTarget.AddToFaction(ActorWhitelistFaction)
        ElseIf result == 1
            akTarget.AddToFaction(ActorBlacklistFaction)
        EndIf
    EndIf
EndFunction

int Function MenuWheel(String[] options, string[] labels) global
    UIMenuBase wheelMenu = uiextensions.GetMenu("UIWheelMenu")
    int i = 0
    int count = options.length 
    while i < count 
        wheelMenu.SetPropertyIndexString(PropertyName = "optionText", index = i, value = options[i])
        wheelMenu.SetPropertyIndexString(PropertyName = "optionLabelText", index = i, value = labels[i])
        wheelMenu.SetPropertyIndexBool("optionEnabled", i, true)
        i += 1
    endwhile 
    return wheelMenu.OpenMenu()
EndFunction

UIMenuBase Function SetWheelEntry(UIMenuBase menu, int menuIndex, string label, string text, bool enabled = true) global
    if(menuIndex > 7)
        ; Menu index out of bounds
        return menu
    endif
    menu.SetPropertyIndexbool(PropertyName = "optionEnabled", index = menuIndex, value = enabled)
    menu.SetPropertyIndexString(PropertyName = "optionText", index = menuIndex, value = text)
    menu.SetPropertyIndexString(PropertyName = "optionLabelText", index = menuIndex, value = label)
    return menu
EndFunction

Actor Function GetTargetFromCrosshair() global
    Actor targetRef = (Game.GetCurrentCrosshairRef() as Actor)
    If targetRef
		Return targetRef
    Else
        Return None
	EndIf
EndFunction
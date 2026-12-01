Scriptname skynet_ChoiceOverlay extends Quest
{Magelight 4-approach dynamic dialogue choice overlay (Peaceful / Bribe / Intimidate / Provoke) with LLM + Speech resolution.}

String Property MOD_ID = "SkyrimNetDynamicQuests" AutoReadOnly
String Property VIEW_NAME = "dialogue" AutoReadOnly
String Property KEY_HOTKEY = "SkyrimNet_ChoiceHotkey" AutoReadOnly
Int Property DEFAULT_HOTKEY = 34 AutoReadOnly ; DXScanCode 34 = G
Int Property DX_TOGGLE_CLASSIC = 67 AutoReadOnly ; DXScanCode 67 = F9
String Property HOLD_OWNER = "SN_ConvoHold" AutoReadOnly
String Property KEY_HELD_LIST = "SN_ConvoHold_Actors" AutoReadOnly
Int Property MAX_HELD = 4 AutoReadOnly

Int _viewId = 0
Bool _uiRegistered = False
Bool _isGenerating = False
Bool _dialogueViewOpen = False
Bool _customUiPreferred = False
Bool _uiVoiceActive = False
Bool _uiVoiceStarting = False
Bool _uiVoiceStopPending = False
Bool _lastObservedRecording = False
Float _uiVoiceStartTime = 0.0
Float _uiVoicePendingHeld = 0.0
Actor _currentTarget = None
String _pendingApproach = ""
Int _pendingGold = 0
String _pendingLine = ""

Actor[] _heldActors
Float[] _heldUntil
Float _lastVoiceSignalTime = 0.0
Int _dxRecordSpeech = 62
Int _dxDirectInput = 24
Int _dxTransform = 65

Int Function GetHotkey()
    Return StorageUtil.GetIntValue(None, KEY_HOTKEY, DEFAULT_HOTKEY)
EndFunction

Function Maintenance()
    _customUiPreferred = False
    _isGenerating = False
    _uiRegistered = False
    _dialogueViewOpen = False
    _uiVoiceActive = False
    _uiVoiceStarting = False
    _uiVoiceStopPending = False
    _lastObservedRecording = False
    _uiVoiceStartTime = 0.0
    _uiVoicePendingHeld = 0.0
    _viewId = 0

    _heldActors = new Actor[4]
    _heldUntil = new Float[4]
    _lastVoiceSignalTime = 0.0

    ReleaseAllPersistedHolds()

    RegisterForModEvent("SkyrimNet_DynamicDialoguePicked", "OnNativeDialoguePicked")
    RegisterForModEvent("SkyrimNet_MorrowindSession", "OnMorrowindSession")
    RegisterForModEvent("SkyrimNet_MorrowindClosed", "OnMorrowindClosed")
    RegisterForModEvent("SkyrimNet_MorrowindVoiceDown", "OnMorrowindVoiceDown")
    RegisterForModEvent("SkyrimNet_MorrowindVoiceUp", "OnMorrowindVoiceUp")

    RegisterForModEvent("Magelight_JS_pickChoice", "OnPickChoice")
    RegisterForModEvent("Magelight_JS_closeOverlay", "OnCloseOverlay")
    RegisterForModEvent("Magelight_JS_pickVanillaTopic", "OnMagelightPickVanilla")
    RegisterForModEvent("Magelight_JS_pickTag", "OnMagelightPickTag")
    RegisterForModEvent("Magelight_JS_closeDialogue", "OnMagelightCloseDialogue")
    RegisterForModEvent("Magelight_JS_toggleClassicMode", "OnMagelightToggleClassic")
    RegisterForModEvent("Magelight_JS_toggleVoice", "OnMagelightToggleVoice")
    RegisterForModEvent("Magelight_JS_voiceKeyDown", "OnMagelightVoiceKeyDown")
    RegisterForModEvent("Magelight_JS_voiceKeyUp", "OnMagelightVoiceKeyUp")

    RegisterForModEvent("SkyrimNet_SpeechStarted", "OnSkyrimNetDialogueSignal")
    RegisterForModEvent("SkyrimNet_SpeechComplete", "OnSkyrimNetDialogueSignal")
    RegisterForModEvent("SkyrimNet_AudioStarted", "OnSkyrimNetDialogueSignal")
    RegisterForModEvent("SkyrimNet_AudioEnded", "OnSkyrimNetDialogueSignal")
    RegisterForModEvent("SkyrimNet_OnPackageAdded", "OnSkyrimNetPackageAdded")
    RegisterForModEvent("SkyrimNet_VoiceActivity", "OnNativeVoiceActivity")

    UnregisterForAllKeys()
    RegisterVoiceHoldKeys()
    RegisterForSingleUpdate(1.0)

    If SKSE.GetPluginVersion("SkyrimNetDynamicDialogue") < 0
        Int keyCode = GetHotkey()
        If keyCode > 0
            RegisterForKey(keyCode)
        EndIf
    EndIf

    EnsureMagelightView()
EndFunction

Event OnUpdate()
    If !_uiRegistered
        EnsureMagelightView()
    EndIf

    TickConversationHold()
    If _dialogueViewOpen || _uiVoiceActive || _lastObservedRecording
        RegisterForSingleUpdate(0.25)
    ElseIf HasAnyHeldActor()
        RegisterForSingleUpdate(0.4)
    Else
        RegisterForSingleUpdate(0.6)
    EndIf
EndEvent

Int Function VkToDxScanCode(Int aiVk)
    If aiVk <= 0
        Return -1
    EndIf
    ; Function keys F1-F12 (VK 112..123)
    If aiVk == 112
        Return 59
    ElseIf aiVk == 113
        Return 60
    ElseIf aiVk == 114
        Return 61
    ElseIf aiVk == 115
        Return 62
    ElseIf aiVk == 116
        Return 63
    ElseIf aiVk == 117
        Return 64
    ElseIf aiVk == 118
        Return 65
    ElseIf aiVk == 119
        Return 66
    ElseIf aiVk == 120
        Return 67
    ElseIf aiVk == 121
        Return 68
    ElseIf aiVk == 122
        Return 87
    ElseIf aiVk == 123
        Return 88
    EndIf
    ; Top-row digits 0..9 (VK 48..57)
    If aiVk == 48
        Return 11
    ElseIf aiVk >= 49 && aiVk <= 57
        Return (aiVk - 49) + 2
    EndIf
    ; Letters A..Z (VK 65..90)
    If aiVk == 65
        Return 30
    ElseIf aiVk == 66
        Return 48
    ElseIf aiVk == 67
        Return 46
    ElseIf aiVk == 68
        Return 32
    ElseIf aiVk == 69
        Return 18
    ElseIf aiVk == 70
        Return 33
    ElseIf aiVk == 71
        Return 34
    ElseIf aiVk == 72
        Return 35
    ElseIf aiVk == 73
        Return 23
    ElseIf aiVk == 74
        Return 36
    ElseIf aiVk == 75
        Return 37
    ElseIf aiVk == 76
        Return 38
    ElseIf aiVk == 77
        Return 50
    ElseIf aiVk == 78
        Return 49
    ElseIf aiVk == 79
        Return 24
    ElseIf aiVk == 80
        Return 25
    ElseIf aiVk == 81
        Return 16
    ElseIf aiVk == 82
        Return 19
    ElseIf aiVk == 83
        Return 31
    ElseIf aiVk == 84
        Return 20
    ElseIf aiVk == 85
        Return 22
    ElseIf aiVk == 86
        Return 47
    ElseIf aiVk == 87
        Return 17
    ElseIf aiVk == 88
        Return 45
    ElseIf aiVk == 89
        Return 21
    ElseIf aiVk == 90
        Return 44
    EndIf
    ; Numpad 0..9 (VK 96..105)
    If aiVk == 96
        Return 82
    ElseIf aiVk == 97
        Return 79
    ElseIf aiVk == 98
        Return 80
    ElseIf aiVk == 99
        Return 81
    ElseIf aiVk == 100
        Return 75
    ElseIf aiVk == 101
        Return 76
    ElseIf aiVk == 102
        Return 77
    ElseIf aiVk == 103
        Return 71
    ElseIf aiVk == 104
        Return 72
    ElseIf aiVk == 105
        Return 73
    EndIf
    If aiVk == 32
        Return 57
    ElseIf aiVk == 9
        Return 15
    ElseIf aiVk == 20
        Return 58
    ElseIf aiVk == 192
        Return 41
    EndIf
    Return -1
EndFunction

Function RegisterVoiceHoldKeys()
    Int vkRecord = SkyrimNetApi.GetConfigInt("Hotkey", "recordSpeech", 115)
    Int vkDirect = SkyrimNetApi.GetConfigInt("Hotkey", "voiceDirectInput", 79)
    Int vkTrans = SkyrimNetApi.GetConfigInt("Hotkey", "voiceDialogueTransform", 118)
    Int vkText = SkyrimNetApi.GetConfigInt("Hotkey", "textInput", 112)

    _dxRecordSpeech = VkToDxScanCode(vkRecord)
    _dxDirectInput = VkToDxScanCode(vkDirect)
    _dxTransform = VkToDxScanCode(vkTrans)
    Int dxText = VkToDxScanCode(vkText)
    StorageUtil.SetIntValue(None, "SN_ConvoHold_DxText", dxText)

    If _dxRecordSpeech > 0
        RegisterForKey(_dxRecordSpeech)
    EndIf
    If _dxDirectInput > 0 && _dxDirectInput != _dxRecordSpeech
        RegisterForKey(_dxDirectInput)
    EndIf
    If _dxTransform > 0 && _dxTransform != _dxRecordSpeech && _dxTransform != _dxDirectInput
        RegisterForKey(_dxTransform)
    EndIf
    If dxText > 0 && dxText != _dxRecordSpeech && dxText != _dxDirectInput && dxText != _dxTransform
        RegisterForKey(dxText)
    EndIf
    If DX_TOGGLE_CLASSIC > 0
        RegisterForKey(DX_TOGGLE_CLASSIC)
    EndIf
EndFunction

Bool Function IsWhisperModeActive()
    Float curMax = SkyrimNetApi.GetConfigFloat("game", "interaction.maxDistance", 910.0)
    Float whisperMax = SkyrimNetApi.GetConfigFloat("game", "interaction.whisperMaxDistance", 250.0)
    Return curMax <= (whisperMax + 15.0)
EndFunction

Float Function GetHoldDuration()
    If IsWhisperModeActive()
        Return 60.0
    EndIf
    Return 45.0
EndFunction

Float Function GetReleaseDistance()
    If IsWhisperModeActive()
        Return 550.0
    EndIf
    Return 650.0
EndFunction

Bool Function CanHoldActor(Actor akActor)
    If !akActor
        Return False
    EndIf
    Actor player = Game.GetPlayer()
    If !player || akActor == player
        Return False
    EndIf
    If akActor.IsDead() || akActor.IsDisabled() || !akActor.Is3DLoaded()
        Return False
    EndIf
    If akActor.IsInCombat() || player.IsInCombat() || akActor.IsBleedingOut()
        Return False
    EndIf
    If akActor.IsOnMount() || akActor.IsUnconscious() || akActor.IsGhost()
        Return False
    EndIf
    Return True
EndFunction

Int Function FindHeldSlot(Actor akActor)
    If !akActor || !_heldActors
        Return -1
    EndIf
    Int i = 0
    While i < _heldActors.Length
        If _heldActors[i] == akActor
            Return i
        EndIf
        i += 1
    EndWhile
    Return -1
EndFunction

Bool Function HasAnyHeldActor()
    If !_heldActors
        Return False
    EndIf
    Int i = 0
    While i < _heldActors.Length
        If _heldActors[i] != None
            Return True
        EndIf
        i += 1
    EndWhile
    Return False
EndFunction

Package Function GetHoldWaitPackage()
    Return Game.GetFormFromFile(0x0005DA58, "SeverActions.esp") as Package
EndFunction

Function ApplyConversationFacing(Actor akActor, Actor akPlayer, Bool abInitial)
    If !akActor || !akPlayer
        Return
    EndIf
    If akActor.GetSitState() == 0 && akActor.GetSleepState() == 0 && !akActor.IsSwimming() && !akActor.IsOnMount()
        Float dh = akActor.GetHeadingAngle(akPlayer)
        Float threshold = 30.0
        If abInitial
            threshold = 18.0
        EndIf
        If Math.Abs(dh) > threshold
            Float newZ = akActor.GetAngleZ() + dh
            If newZ < 0.0
                newZ += 360.0
            ElseIf newZ >= 360.0
                newZ -= 360.0
            EndIf
            akActor.SetAngle(0.0, 0.0, newZ)
        EndIf
    EndIf
    akActor.SetHeadTracking(True)
    akActor.SetLookAt(akPlayer, False)
EndFunction

Function ReleaseAllPersistedHolds()
    Package waitPkg = GetHoldWaitPackage()
    Int n = StorageUtil.FormListCount(None, KEY_HELD_LIST)
    Int i = 0
    While i < n
        Actor a = StorageUtil.FormListGet(None, KEY_HELD_LIST, i) as Actor
        If a
            If waitPkg
                ActorUtil.RemovePackageOverride(a, waitPkg)
            EndIf
            a.SetDontMove(False)
            a.ClearLookAt()
            SkyrimNetApi.ReleaseHeldPackages(a, HOLD_OWNER)
            a.EvaluatePackage()
        EndIf
        i += 1
    EndWhile
    StorageUtil.FormListClear(None, KEY_HELD_LIST)
EndFunction

Function ReleaseSlot(Int aiSlot)
    If !_heldActors || aiSlot < 0 || aiSlot >= _heldActors.Length
        Return
    EndIf
    Actor a = _heldActors[aiSlot]
    _heldActors[aiSlot] = None
    _heldUntil[aiSlot] = 0.0
    If a
        Package waitPkg = GetHoldWaitPackage()
        If waitPkg
            ActorUtil.RemovePackageOverride(a, waitPkg)
        EndIf
        a.SetDontMove(False)
        a.ClearLookAt()
        SkyrimNetApi.ReleaseHeldPackages(a, HOLD_OWNER)
        a.EvaluatePackage()
        StorageUtil.FormListRemove(None, KEY_HELD_LIST, a, True)
    EndIf
EndFunction

Function ReleaseHeldActor(Actor akActor)
    Int idx = FindHeldSlot(akActor)
    If idx >= 0
        ReleaseSlot(idx)
    ElseIf akActor
        Package waitPkg = GetHoldWaitPackage()
        If waitPkg
            ActorUtil.RemovePackageOverride(akActor, waitPkg)
        EndIf
        akActor.SetDontMove(False)
        akActor.ClearLookAt()
        SkyrimNetApi.ReleaseHeldPackages(akActor, HOLD_OWNER)
        akActor.EvaluatePackage()
        StorageUtil.FormListRemove(None, KEY_HELD_LIST, akActor, True)
    EndIf
EndFunction

Function HoldConversationActor(Actor akActor)
    If !CanHoldActor(akActor) || !_heldActors || !_heldUntil
        Return
    EndIf
    Actor player = Game.GetPlayer()
    Float until = Utility.GetCurrentRealTime() + GetHoldDuration()
    Int existing = FindHeldSlot(akActor)
    If existing >= 0
        _heldUntil[existing] = until
        ApplyConversationFacing(akActor, player, False)
        Return
    EndIf

    Int freeIdx = -1
    Int oldestIdx = 0
    Float oldestUntil = _heldUntil[0]
    Int i = 0
    While i < _heldActors.Length
        If _heldActors[i] == None
            freeIdx = i
            i = _heldActors.Length
        Else
            If _heldUntil[i] < oldestUntil
                oldestUntil = _heldUntil[i]
                oldestIdx = i
            EndIf
            i += 1
        EndIf
    EndWhile

    If freeIdx < 0
        ReleaseSlot(oldestIdx)
        freeIdx = oldestIdx
    EndIf

    _heldActors[freeIdx] = akActor
    _heldUntil[freeIdx] = until
    StorageUtil.FormListAdd(None, KEY_HELD_LIST, akActor, False)
    Package waitPkg = GetHoldWaitPackage()
    If waitPkg
        ActorUtil.AddPackageOverride(akActor, waitPkg, 95, 1)
        akActor.EvaluatePackage()
    Else
        akActor.SetDontMove(True)
        akActor.EvaluatePackage()
    EndIf
    ApplyConversationFacing(akActor, player, True)
EndFunction

Bool Function IsIntentionalMovementPackage(String asPkg)
    If asPkg == ""
        Return False
    EndIf
    If StringUtil.Find(asPkg, "Sandbox") >= 0 || StringUtil.Find(asPkg, "Wait") >= 0 || StringUtil.Find(asPkg, "TalkTo") >= 0 || StringUtil.Find(asPkg, "Listen") >= 0
        Return False
    EndIf
    Return StringUtil.Find(asPkg, "Follow") >= 0 || StringUtil.Find(asPkg, "Travel") >= 0 || StringUtil.Find(asPkg, "Escort") >= 0 || StringUtil.Find(asPkg, "GoTo") >= 0 || StringUtil.Find(asPkg, "Flee") >= 0 || StringUtil.Find(asPkg, "Leave") >= 0
EndFunction

Actor Function FindVoiceTarget()
    Actor player = Game.GetPlayer()
    If !player
        Return None
    EndIf
    Bool whisper = IsWhisperModeActive()
    Float maxCross = 910.0
    Float maxScan = 520.0
    If whisper
        maxCross = 550.0
        maxScan = 420.0
    EndIf

    Actor cross = Game.GetCurrentCrosshairRef() as Actor
    If CanHoldActor(cross) && player.GetDistance(cross) <= maxCross
        Return cross
    EndIf

    Actor[] near = PO3_SKSEFunctions.GetActorsByProcessingLevel(0)
    If !near
        Return None
    EndIf
    Actor best = None
    Float bestScore = 99999.0
    Int i = 0
    While i < near.Length
        Actor a = near[i]
        If CanHoldActor(a)
            Float d = player.GetDistance(a)
            If d <= maxScan
                Float ang = Math.Abs(player.GetHeadingAngle(a))
                Bool talkingToMe = (a.GetDialogueTarget() == player)
                If talkingToMe || ang <= 95.0
                    Float score = d + ang * 8.0
                    If talkingToMe
                        score -= 250.0
                    EndIf
                    If score < bestScore
                        bestScore = score
                        best = a
                    EndIf
                EndIf
            EndIf
        EndIf
        i += 1
    EndWhile
    Return best
EndFunction

Function OnVoiceActivityDetected(Actor akExplicitTarget)
    Float now = Utility.GetCurrentRealTime()
    _lastVoiceSignalTime = now
    Actor player = Game.GetPlayer()
    Float maxDist = GetReleaseDistance()

    If _heldActors && player
        Cell pCell = player.GetParentCell()
        Float until = now + GetHoldDuration()
        Int i = 0
        While i < _heldActors.Length
            Actor a = _heldActors[i]
            If a
                If CanHoldActor(a) && a.GetParentCell() == pCell && player.GetDistance(a) <= maxDist
                    _heldUntil[i] = until
                    ApplyConversationFacing(a, player, False)
                Else
                    ReleaseSlot(i)
                EndIf
            EndIf
            i += 1
        EndWhile
    EndIf

    If akExplicitTarget
        HoldConversationActor(akExplicitTarget)
    Else
        Actor t = FindVoiceTarget()
        If t
            HoldConversationActor(t)
        EndIf
    EndIf
EndFunction

Event OnNativeVoiceActivity(String eventName, String strArg, Float numArg, Form sender)
    OnVoiceActivityDetected(sender as Actor)
    If _dialogueViewOpen && _viewId > 0
        Magelight.Call(_viewId, "onGameSignal", eventName)
    EndIf
EndEvent

Event OnSkyrimNetDialogueSignal(String eventName, String strArg, Float numArg, Form sender)
    If _dialogueViewOpen && _viewId > 0
        Magelight.Call(_viewId, "onGameSignal", eventName)
    EndIf
    Actor spk = sender as Actor
    If !CanHoldActor(spk)
        Return
    EndIf
    Actor player = Game.GetPlayer()
    Bool alreadyHeld = (FindHeldSlot(spk) >= 0)
    Float dist = player.GetDistance(spk)
    Bool recentVoice = ((Utility.GetCurrentRealTime() - _lastVoiceSignalTime) <= 75.0 && dist <= GetReleaseDistance())
    Bool targetIsPlayer = (spk.GetDialogueTarget() == player && dist <= GetReleaseDistance())
    Bool whisperClose = (IsWhisperModeActive() && dist <= 325.0 && (spk == (Game.GetCurrentCrosshairRef() as Actor) || spk.GetDialogueTarget() == player))
    If alreadyHeld || UI.IsMenuOpen("Dialogue Menu") || recentVoice || targetIsPlayer || whisperClose
        HoldConversationActor(spk)
    EndIf
EndEvent

Event OnSkyrimNetPackageAdded(String eventName, String strArg, Float numArg, Form sender)
    Actor a = sender as Actor
    If a && FindHeldSlot(a) >= 0 && IsIntentionalMovementPackage(strArg)
        ReleaseHeldActor(a)
    EndIf
EndEvent

Function TickConversationHold()
    If _dialogueViewOpen
        If !UI.IsMenuOpen("Dialogue Menu") || UI.IsMenuOpen("BarterMenu") || UI.IsMenuOpen("Training Menu") || UI.IsMenuOpen("GiftMenu") || UI.IsMenuOpen("ContainerMenu") || Game.GetPlayer().IsInCombat()
            CloseMorrowindView(False)
        EndIf
    EndIf
    If !_heldActors
        Return
    EndIf
    Bool recording = SkyrimNetApi.IsRecordingInput()
    Bool queued = (SkyrimNetApi.GetSpeechQueueSize() > 0)
    Bool dlgOpen = UI.IsMenuOpen("Dialogue Menu")
    Bool inMenu = Utility.IsInMenuMode()

    If recording
        OnVoiceActivityDetected(None)
    EndIf

    Actor player = Game.GetPlayer()
    If !player
        Return
    EndIf
    Cell pCell = player.GetParentCell()
    Float now = Utility.GetCurrentRealTime()
    Float maxDist = GetReleaseDistance()

    Int i = 0
    While i < _heldActors.Length
        Actor a = _heldActors[i]
        If a
            If !CanHoldActor(a) || a.GetParentCell() != pCell || player.GetDistance(a) > maxDist
                ReleaseSlot(i)
            ElseIf recording || queued || dlgOpen || _dialogueViewOpen || inMenu
                _heldUntil[i] = now + GetHoldDuration()
                ApplyConversationFacing(a, player, False)
            ElseIf now >= _heldUntil[i]
                ReleaseSlot(i)
            Else
                ApplyConversationFacing(a, player, False)
            EndIf
        EndIf
        i += 1
    EndWhile

    If _dialogueViewOpen && _viewId > 0 && !_uiVoiceStarting
        If recording != _lastObservedRecording
            _lastObservedRecording = recording
            If recording
                Magelight.Call(_viewId, "onGameSignal", "recording_started")
            Else
                _uiVoiceActive = False
                _uiVoiceStopPending = False
                SkyrimNetApi.SetCppHotkeysEnabled(True)
                Magelight.Call(_viewId, "onGameSignal", "recording_stopped")
                If UI.IsMenuOpen("Dialogue Menu") && !Magelight.IsUIModeActive()
                    Magelight.RequestUIMode(_viewId, False)
                EndIf
            EndIf
        EndIf
    EndIf

    If _dialogueViewOpen && !_uiVoiceActive && !_uiVoiceStarting && !recording && _viewId > 0 && UI.IsMenuOpen("Dialogue Menu") && !Magelight.IsUIModeActive()
        Magelight.RequestUIMode(_viewId, False)
    EndIf
EndFunction

Function EnsureMagelightView()
    If _uiRegistered && _viewId > 0
        Return
    EndIf
    If !Magelight.IsReady()
        Return
    EndIf
    Magelight.RegisterMod(MOD_ID, "SkyrimNet Dialogue")
    Magelight.SetNetworkPolicy(MOD_ID, "loopback")
    Int existing = Magelight.FindView(MOD_ID, VIEW_NAME)
    If existing > 0
        Magelight.DestroyView(existing)
    EndIf
    _viewId = Magelight.CreateView(MOD_ID, VIEW_NAME, "index.html", 0, 0, 0, 0, "modal", "top-left", False, False)
    If _viewId > 0
        Magelight.RegisterListener(_viewId, "pickVanillaTopic")
        Magelight.RegisterListener(_viewId, "pickTag")
        Magelight.RegisterListener(_viewId, "closeDialogue")
        Magelight.RegisterListener(_viewId, "toggleClassicMode")
        Magelight.RegisterListener(_viewId, "pickChoice")
        Magelight.RegisterListener(_viewId, "closeOverlay")
        Magelight.RegisterListener(_viewId, "toggleVoice")
        Magelight.RegisterListener(_viewId, "voiceKeyDown")
        Magelight.RegisterListener(_viewId, "voiceKeyUp")
        _uiRegistered = True
        self.SendModEvent("SkyrimNet_SetCustomDialogueUI", "", 0.0)
    EndIf
EndFunction

Function StartUiVoiceRecording()
    If _uiVoiceActive || _uiVoiceStarting || !_dialogueViewOpen || _viewId <= 0
        Return
    EndIf
    If SkyrimNetApi.IsRecordingInput()
        _lastObservedRecording = True
        Magelight.Call(_viewId, "onGameSignal", "recording_started")
        Return
    EndIf
    _uiVoiceActive = True
    _uiVoiceStarting = True
    _uiVoiceStopPending = False
    _uiVoicePendingHeld = 0.0
    _uiVoiceStartTime = Utility.GetCurrentRealTime()
    If _currentTarget
        HoldConversationActor(_currentTarget)
    EndIf

    SkyrimNetApi.SetCppHotkeysEnabled(False)
    Magelight.ReleaseUIMode(MOD_ID)

    Int tries = 0
    While tries < 15 && Magelight.IsUIModeActive()
        Utility.WaitMenuMode(0.015)
        tries += 1
    EndWhile

    SkyrimNetApi.TriggerRecordSpeechPressed()

    Int recTries = 0
    While recTries < 35 && !SkyrimNetApi.IsRecordingInput() && _dialogueViewOpen
        Utility.WaitMenuMode(0.015)
        recTries += 1
    EndWhile

    _uiVoiceStarting = False
    Bool started = SkyrimNetApi.IsRecordingInput()
    If started
        _lastObservedRecording = True
        If _dialogueViewOpen && _viewId > 0
            Magelight.Call(_viewId, "onGameSignal", "recording_started")
        EndIf
    Else
        _uiVoiceActive = False
        _uiVoiceStopPending = False
        SkyrimNetApi.SetCppHotkeysEnabled(True)
        If _dialogueViewOpen && _viewId > 0 && UI.IsMenuOpen("Dialogue Menu")
            Magelight.Call(_viewId, "onGameSignal", "recording_cancelled")
            Magelight.RequestUIMode(_viewId, False)
        EndIf
        Return
    EndIf

    If _uiVoiceStopPending || !_dialogueViewOpen
        FinishUiVoiceRecording(_uiVoicePendingHeld)
        Return
    EndIf

    RegisterForSingleUpdate(0.15)
EndFunction

Function FinishUiVoiceRecording(Float afHeldSec)
    Float held = afHeldSec
    If held <= 0.0
        held = Utility.GetCurrentRealTime() - _uiVoiceStartTime
    EndIf
    If held < 0.35
        held = 0.35
    EndIf

    If SkyrimNetApi.IsRecordingInput()
        SkyrimNetApi.TriggerRecordSpeechReleased(held)
        Int stopTries = 0
        While stopTries < 35 && SkyrimNetApi.IsRecordingInput()
            Utility.WaitMenuMode(0.015)
            stopTries += 1
        EndWhile
    EndIf

    _lastObservedRecording = SkyrimNetApi.IsRecordingInput()
    _uiVoiceActive = False
    _uiVoiceStarting = False
    _uiVoiceStopPending = False
    SkyrimNetApi.SetCppHotkeysEnabled(True)
    If _currentTarget
        HoldConversationActor(_currentTarget)
    EndIf
    If _dialogueViewOpen && _viewId > 0 && UI.IsMenuOpen("Dialogue Menu")
        Magelight.Call(_viewId, "onGameSignal", "recording_stopped")
        Magelight.RequestUIMode(_viewId, False)
    EndIf
EndFunction

Function StopUiVoiceRecording(Float afHeldSec)
    _uiVoiceStopPending = True
    _uiVoicePendingHeld = afHeldSec
    If _uiVoiceStarting
        Return
    EndIf
    FinishUiVoiceRecording(afHeldSec)
EndFunction

Event OnMorrowindVoiceDown(String eventName, String strArg, Float numArg, Form sender)
    If !_dialogueViewOpen || _viewId <= 0
        Return
    EndIf
    If !_uiVoiceActive && !_uiVoiceStarting
        StartUiVoiceRecording()
    EndIf
EndEvent

Event OnMorrowindVoiceUp(String eventName, String strArg, Float numArg, Form sender)
    If _uiVoiceActive || _uiVoiceStarting || SkyrimNetApi.IsRecordingInput()
        StopUiVoiceRecording(numArg)
    EndIf
EndEvent

Event OnMagelightVoiceKeyDown(String eventName, String strArg, Float numArg, Form sender)
    If !_dialogueViewOpen || _viewId <= 0
        Return
    EndIf
    If !_uiVoiceActive && !_uiVoiceStarting
        StartUiVoiceRecording()
    EndIf
EndEvent

Event OnMagelightVoiceKeyUp(String eventName, String strArg, Float numArg, Form sender)
    If _uiVoiceActive || _uiVoiceStarting || SkyrimNetApi.IsRecordingInput()
        StopUiVoiceRecording(Utility.GetCurrentRealTime() - _uiVoiceStartTime)
    EndIf
EndEvent

Event OnMagelightToggleVoice(String eventName, String strArg, Float numArg, Form sender)
    If !_dialogueViewOpen || _viewId <= 0
        Return
    EndIf
    If _uiVoiceActive || _uiVoiceStarting || SkyrimNetApi.IsRecordingInput()
        StopUiVoiceRecording(Utility.GetCurrentRealTime() - _uiVoiceStartTime)
    Else
        StartUiVoiceRecording()
    EndIf
EndEvent

Function CloseMorrowindView(Bool abCloseVanillaMenu)
    _dialogueViewOpen = False
    If _uiVoiceActive || _uiVoiceStarting || SkyrimNetApi.IsRecordingInput()
        _uiVoiceStopPending = True
        If SkyrimNetApi.IsRecordingInput()
            Float held = Utility.GetCurrentRealTime() - _uiVoiceStartTime
            If held < 0.35
                held = 0.35
            EndIf
            SkyrimNetApi.TriggerRecordSpeechReleased(held)
        EndIf
    EndIf
    _uiVoiceActive = False
    _uiVoiceStarting = False
    _uiVoiceStopPending = False
    _lastObservedRecording = False
    SkyrimNetApi.SetCppHotkeysEnabled(True)
    If _viewId > 0
        Magelight.Call(_viewId, "closeSession", "")
        Magelight.ShowView(_viewId, False)
    EndIf
    Magelight.ReleaseUIMode(MOD_ID)
    If abCloseVanillaMenu
        self.SendModEvent("SkyrimNet_CloseDialogueMenu", "", 0.0)
    EndIf
EndFunction

Event OnMorrowindSession(String eventName, String strArg, Float numArg, Form sender)
    EnsureMagelightView()
    If _viewId <= 0 || !_customUiPreferred
        self.SendModEvent("SkyrimNet_SetCustomDialogueUI", "", 0.0)
        Return
    EndIf

    Actor target = sender as Actor
    If target
        _currentTarget = target
        HoldConversationActor(target)
    EndIf

    skynet_DynamicQuests dq = (self as Quest) as skynet_DynamicQuests
    skynet_QuestAdapter qa = (self as Quest) as skynet_QuestAdapter
    String questTitle = ""
    String spkUuid = ""
    If target
        spkUuid = SkyrimNetApi.GetEntityUUID(target)
        If dq
            questTitle = dq.GetSlotTitleForActor(target)
        EndIf
        If questTitle == "" && qa
            questTitle = qa.DescribeAssociatedQuests(target)
        EndIf
    EndIf
    If questTitle == ""
        questTitle = "Свободная сцена"
    EndIf

    String baseRaw = strArg
    If baseRaw == ""
        baseRaw = "{}"
    EndIf

    _lastObservedRecording = SkyrimNetApi.IsRecordingInput()
    String q = StringUtil.AsChar(34)
    String wrapped = "{" + q + "base" + q + ":" + baseRaw + "," + q + "speakerUuid" + q + ":" + q + EscapeJson(spkUuid) + q + "," + q + "questTitle" + q + ":" + q + EscapeJson(questTitle) + q + "}"
    Magelight.Call(_viewId, "openSession", wrapped)
    If _lastObservedRecording
        Magelight.Call(_viewId, "onGameSignal", "recording_started")
    EndIf
    Magelight.ShowView(_viewId, True)
    Magelight.RequestUIMode(_viewId, False)
    _dialogueViewOpen = True
    RegisterForSingleUpdate(0.25)
EndEvent

Event OnMorrowindClosed(String eventName, String strArg, Float numArg, Form sender)
    CloseMorrowindView(False)
EndEvent

Event OnMagelightPickVanilla(String eventName, String strArg, Float numArg, Form sender)
    CloseMorrowindView(False)
    Int idx = strArg as Int
    self.SendModEvent("SkyrimNet_ClickVanillaTopic", "", idx as Float)
EndEvent

Event OnMagelightPickTag(String eventName, String strArg, Float numArg, Form sender)
    If strArg == ""
        Return
    EndIf
    String[] parts = StringUtil.Split(strArg, "|")
    If !parts || parts.Length < 3
        Return
    EndIf
    String cat = parts[0]
    Int gold = parts[1] as Int
    String line = parts[2]
    Int pIdx = 3
    While pIdx < parts.Length
        line += " " + parts[pIdx]
        pIdx += 1
    EndWhile

    If cat == "peaceful" || cat == "bribe" || cat == "intimidate" || cat == "provoke"
        ProcessPickedChoice(_currentTarget, cat + "|" + gold + "|" + line)
        Return
    EndIf

    Actor player = Game.GetPlayer()
    If _currentTarget && player
        SkyrimNetApi.RegisterDialogueToListener(player, _currentTarget, line)
        SkyrimNetApi.TriggerPlayerTTS(line)
        HoldConversationActor(_currentTarget)
        _lastVoiceSignalTime = Utility.GetCurrentRealTime()
    EndIf
EndEvent

Event OnMagelightCloseDialogue(String eventName, String strArg, Float numArg, Form sender)
    CloseMorrowindView(True)
EndEvent

Event OnMagelightToggleClassic(String eventName, String strArg, Float numArg, Form sender)
    _customUiPreferred = False
    CloseMorrowindView(False)
    self.SendModEvent("SkyrimNet_SetCustomDialogueUI", "", 0.0)
    Debug.Notification("Классический диалог включён (F9 — вернуть теги)")
EndEvent

Bool Function IsBlockedByMenu()
    Return UI.IsMenuOpen("Console") || UI.IsMenuOpen("Journal Menu") || UI.IsMenuOpen("InventoryMenu") || UI.IsMenuOpen("MagicMenu") || UI.IsMenuOpen("MapMenu") || UI.IsMenuOpen("TweenMenu") || UI.IsMenuOpen("ContainerMenu") || UI.IsMenuOpen("BarterMenu")
EndFunction

Actor Function FindConversationTarget()
    Actor cross = Game.GetCurrentCrosshairRef() as Actor
    Actor player = Game.GetPlayer()
    If cross && cross != player && !cross.IsDead()
        Return cross
    EndIf

    Actor[] near = PO3_SKSEFunctions.GetActorsByProcessingLevel(0)
    If !near
        Return None
    EndIf
    Actor best = None
    Float bestDist = 650.0
    Int i = 0
    While i < near.Length
        Actor a = near[i]
        If a && a != player && !a.IsDead()
            Float d = player.GetDistance(a)
            If d < bestDist
                bestDist = d
                best = a
            EndIf
        EndIf
        i += 1
    EndWhile
    Return best
EndFunction

String Function EscapeJson(String asText)
    If asText == ""
        Return ""
    EndIf
    String q = StringUtil.AsChar(34)
    String bs = StringUtil.AsChar(92)
    String lf = StringUtil.AsChar(10)
    String cr = StringUtil.AsChar(13)
    String tab = StringUtil.AsChar(9)
    String out = ""
    Int n = StringUtil.GetLength(asText)
    Int i = 0
    While i < n
        String ch = StringUtil.GetNthChar(asText, i)
        If ch == q || ch == bs || ch == lf || ch == cr || ch == tab
            out += " "
        Else
            out += ch
        EndIf
        i += 1
    EndWhile
    Return out
EndFunction

String Function ExtractJsonObject(String asText)
    If asText == ""
        Return ""
    EndIf
    Int firstBrace = StringUtil.Find(asText, "{")
    If firstBrace < 0
        Return ""
    EndIf
    Int lastBrace = -1
    Int pos = firstBrace
    While pos >= 0
        lastBrace = pos
        pos = StringUtil.Find(asText, "}", pos + 1)
    EndWhile
    If lastBrace <= firstBrace
        Return ""
    EndIf
    Return StringUtil.Substring(asText, firstBrace, (lastBrace - firstBrace) + 1)
EndFunction

Event OnKeyDown(Int keyCode)
    Int dxText = StorageUtil.GetIntValue(None, "SN_ConvoHold_DxText", 59)
    If keyCode > 0 && (keyCode == _dxRecordSpeech || keyCode == _dxDirectInput || keyCode == _dxTransform || keyCode == dxText)
        OnVoiceActivityDetected(None)
        Return
    EndIf
    If keyCode == DX_TOGGLE_CLASSIC
        _customUiPreferred = !_customUiPreferred
        If _customUiPreferred
            EnsureMagelightView()
            self.SendModEvent("SkyrimNet_SetCustomDialogueUI", "", 1.0)
            Debug.Notification("Диалог с тегами включён (F9 — переключить)")
        Else
            CloseMorrowindView(False)
            self.SendModEvent("SkyrimNet_SetCustomDialogueUI", "", 0.0)
            Debug.Notification("Классический диалог включён (F9 — вернуть теги)")
        EndIf
        Return
    EndIf
    If SKSE.GetPluginVersion("SkyrimNetDynamicDialogue") >= 0
        Return
    EndIf
    If keyCode != GetHotkey() || _isGenerating
        Return
    EndIf
    If IsBlockedByMenu() || Magelight.IsUIModeActive()
        Return
    EndIf

    EnsureMagelightView()
    If _viewId <= 0
        Debug.Notification("Magelight UI не готов для выбора подходов")
        Return
    EndIf

    Actor target = FindConversationTarget()
    If !target
        Debug.Notification("Наведите взгляд на собеседника для выбора подхода")
        Return
    EndIf

    _currentTarget = target
    _isGenerating = True

    skynet_DynamicQuests dq = (self as Quest) as skynet_DynamicQuests
    skynet_QuestAdapter qa = (self as Quest) as skynet_QuestAdapter
    String questTitle = ""
    If dq
        questTitle = dq.GetSlotTitleForActor(target)
    EndIf
    If questTitle == "" && qa
        questTitle = qa.DescribeAssociatedQuests(target)
    EndIf
    If questTitle == ""
        questTitle = "Свободная сцена"
    EndIf

    String q = StringUtil.AsChar(34)
    String inCombatStr = "false"
    If target.IsInCombat()
        inCombatStr = "true"
    EndIf

    String npcName = target.GetDisplayName()
    String loadJson = "{" + q + "npcName" + q + ":" + q + EscapeJson(npcName) + q + "," + q + "questTitle" + q + ":" + q + EscapeJson(questTitle) + q + "}"
    Magelight.Call(_viewId, "setLoading", loadJson)
    Magelight.ShowView(_viewId, True)
    Magelight.RequestUIMode(_viewId, True)

    String ctx = "{" + q + "npcName" + q + ":" + q + EscapeJson(npcName) + q + \
        "," + q + "npcUuid" + q + ":" + q + SkyrimNetApi.GetEntityUUID(target) + q + \
        "," + q + "questContext" + q + ":" + q + EscapeJson(questTitle) + q + \
        "," + q + "inCombat" + q + ":" + inCombatStr + "}"

    Int queued = SkyrimNetApi.SendCustomPromptToLLM("skynet_dynamic_choices", "dialogue", ctx, self as Quest, "skynet_ChoiceOverlay", "OnChoicesGenerated")
    If queued != 1
        _isGenerating = False
        PushFallbackChoices(npcName, questTitle)
    EndIf
EndEvent

Function PushFallbackChoices(String asNpcName, String asQuestTitle)
    String q = StringUtil.AsChar(34)
    String json = "{" + q + "npcName" + q + ":" + q + EscapeJson(asNpcName) + q + "," + \
        q + "questTitle" + q + ":" + q + EscapeJson(asQuestTitle) + q + "," + \
        q + "choices" + q + ":{" + \
        q + "peaceful" + q + ":{" + q + "line" + q + ":" + q + "Давай без глупостей. Нам нечего делить — давай договоримся спокойно." + q + "," + q + "hint" + q + ":" + q + "Убеждение без крови" + q + "}," + \
        q + "bribe" + q + ":{" + q + "gold" + q + ":100," + q + "line" + q + ":" + q + "Держи сотню септимов и закроем этот вопрос прямо сейчас." + q + "," + q + "hint" + q + ":" + q + "Подкуп золотом" + q + "}," + \
        q + "intimidate" + q + ":{" + q + "line" + q + ":" + q + "Лучше отступи сейчас, пока разговор не закончился для тебя плохо." + q + "," + q + "hint" + q + ":" + q + "Давление и запугивание" + q + "}," + \
        q + "provoke" + q + ":{" + q + "line" + q + ":" + q + "Смелый только на словах? Ну покажи, на что способен!" + q + "," + q + "hint" + q + ":" + q + "Открытая провокация" + q + "}}}"
    If _viewId > 0
        Magelight.Call(_viewId, "setChoices", json)
    EndIf
EndFunction

Function OnChoicesGenerated(String response, Int success)
    _isGenerating = False
    String npcName = "Собеседник"
    If _currentTarget
        npcName = _currentTarget.GetDisplayName()
    EndIf

    skynet_DynamicQuests dq = (self as Quest) as skynet_DynamicQuests
    skynet_QuestAdapter qa = (self as Quest) as skynet_QuestAdapter
    String questTitle = ""
    If dq && _currentTarget
        questTitle = dq.GetSlotTitleForActor(_currentTarget)
    EndIf
    If questTitle == "" && qa && _currentTarget
        questTitle = qa.DescribeAssociatedQuests(_currentTarget)
    EndIf
    If questTitle == ""
        questTitle = "Свободная сцена"
    EndIf

    String cleanJson = ExtractJsonObject(response)
    If success != 1 || cleanJson == ""
        PushFallbackChoices(npcName, questTitle)
        Return
    EndIf

    String pLine = SkyrimNetApi.GetJsonString(cleanJson, "p", "")
    If pLine == ""
        pLine = SkyrimNetApi.GetJsonString(cleanJson, "peaceful", "Давай договоримся спокойно, без лишней крови.")
    EndIf
    String bLine = SkyrimNetApi.GetJsonString(cleanJson, "b", "")
    If bLine == ""
        bLine = SkyrimNetApi.GetJsonString(cleanJson, "bribe", "Золото поможет нам быстрее понять друг друга.")
    EndIf
    Int gold = SkyrimNetApi.GetJsonInt(cleanJson, "g", 100)
    If gold <= 0
        gold = SkyrimNetApi.GetJsonInt(cleanJson, "gold", 100)
    EndIf
    String iLine = SkyrimNetApi.GetJsonString(cleanJson, "i", "")
    If iLine == ""
        iLine = SkyrimNetApi.GetJsonString(cleanJson, "intimidate", "Подумай дважды, прежде чем вставать у меня на пути.")
    EndIf
    String tLine = SkyrimNetApi.GetJsonString(cleanJson, "t", "")
    If tLine == ""
        tLine = SkyrimNetApi.GetJsonString(cleanJson, "provoke", "Хватит прятаться за словами — действуй!")
    EndIf
    String titleOverride = SkyrimNetApi.GetJsonString(cleanJson, "q", "")
    If titleOverride != ""
        questTitle = titleOverride
    EndIf

    String q = StringUtil.AsChar(34)
    String viewJson = "{" + q + "npcName" + q + ":" + q + EscapeJson(npcName) + q + "," + \
        q + "questTitle" + q + ":" + q + EscapeJson(questTitle) + q + "," + \
        q + "choices" + q + ":{" + \
        q + "peaceful" + q + ":{" + q + "line" + q + ":" + q + EscapeJson(pLine) + q + "," + q + "hint" + q + ":" + q + "Мирный исход / уговоры" + q + "}," + \
        q + "bribe" + q + ":{" + q + "gold" + q + ":" + gold + "," + q + "line" + q + ":" + q + EscapeJson(bLine) + q + "," + q + "hint" + q + ":" + q + "Подкуп: " + gold + " зол." + q + "}," + \
        q + "intimidate" + q + ":{" + q + "line" + q + ":" + q + EscapeJson(iLine) + q + "," + q + "hint" + q + ":" + q + "Угроза и давление" + q + "}," + \
        q + "provoke" + q + ":{" + q + "line" + q + ":" + q + EscapeJson(tLine) + q + "," + q + "hint" + q + ":" + q + "Провокация на конфликт" + q + "}}}"
    If _viewId > 0
        Magelight.Call(_viewId, "setChoices", viewJson)
    EndIf
EndFunction

Event OnCloseOverlay(String eventName, String strArg, Float numArg, Form sender)
    _isGenerating = False
    If _viewId > 0
        Magelight.ShowView(_viewId, False)
    EndIf
    Magelight.ReleaseUIMode(MOD_ID)
EndEvent

Event OnNativeDialoguePicked(String eventName, String strArg, Float numArg, Form sender)
    _isGenerating = False
    ProcessPickedChoice(sender as Actor, strArg)
EndEvent

Event OnPickChoice(String eventName, String strArg, Float numArg, Form sender)
    _isGenerating = False
    If _viewId > 0
        Magelight.ShowView(_viewId, False)
    EndIf
    Magelight.ReleaseUIMode(MOD_ID)

    ProcessPickedChoice(_currentTarget, strArg)
EndEvent

Function ProcessPickedChoice(Actor akTarget, String strArg)
    Actor target = akTarget
    If !target
        target = FindConversationTarget()
    EndIf
    _currentTarget = target

    Actor player = Game.GetPlayer()
    If !target || strArg == ""
        Return
    EndIf

    String[] parts = StringUtil.Split(strArg, "|")
    If !parts || parts.Length < 3
        Return
    EndIf

    _pendingApproach = parts[0]
    _pendingGold = parts[1] as Int
    _pendingLine = parts[2]

    SkyrimNetApi.RegisterDialogueToListener(player, target, _pendingLine)
    SkyrimNetApi.TriggerPlayerTTS(_pendingLine)

    If _pendingApproach != "peaceful" && _pendingApproach != "bribe" && _pendingApproach != "intimidate" && _pendingApproach != "provoke"
        HoldConversationActor(target)
        Return
    EndIf

    String q = StringUtil.AsChar(34)
    String evalCtx = "{" + q + "npcName" + q + ":" + q + EscapeJson(target.GetDisplayName()) + q + \
        "," + q + "npcUuid" + q + ":" + q + SkyrimNetApi.GetEntityUUID(target) + q + \
        "," + q + "approach" + q + ":" + q + EscapeJson(_pendingApproach) + q + \
        "," + q + "goldOffered" + q + ":" + _pendingGold + \
        "," + q + "playerGold" + q + ":" + player.GetGoldAmount() + \
        "," + q + "playerSpeech" + q + ":" + (player.GetAV("Speechcraft") as Int) + \
        "," + q + "playerLine" + q + ":" + q + EscapeJson(_pendingLine) + q + "}"

    Int queued = SkyrimNetApi.SendCustomDecisionToLLM("skynet_approach_outcome", evalCtx, self as Quest, "skynet_ChoiceOverlay", "OnOutcomeEvaluated")
    If queued != 1
        ApplyResolvedApproach("fallback", 1)
    EndIf
EndFunction

Function OnOutcomeEvaluated(String answer, String resultJson, Int success)
    ApplyResolvedApproach(answer, success)
EndFunction

Function ApplyResolvedApproach(String asDecision, Int aiSuccess)
    Actor target = _currentTarget
    Actor player = Game.GetPlayer()
    If !target
        Return
    EndIf

    String outcome = asDecision
    If aiSuccess != 1 || outcome == ""
        ; Speechcraft deterministic fallback when no decision provider is configured
        Float speech = player.GetAV("Speechcraft")
        If _pendingApproach == "bribe"
            If player.GetGoldAmount() >= _pendingGold
                outcome = "success"
            Else
                outcome = "fail"
            EndIf
        ElseIf _pendingApproach == "provoke"
            outcome = "success"
        ElseIf speech >= 35.0
            outcome = "success"
        Else
            outcome = "partial"
        EndIf
    EndIf

    skynet_FollowerConsistency fc = (self as Quest) as skynet_FollowerConsistency
    skynet_DynamicQuests dq = (self as Quest) as skynet_DynamicQuests
    skynet_QuestAdapter qa = (self as Quest) as skynet_QuestAdapter

    If _pendingApproach == "provoke"
        CloseMorrowindView(True)
        ReleaseHeldActor(target)
        target.SetAV("Aggression", 2.0)
        target.StartCombat(player)
        If dq
            Int slotP = dq.FindSlotForActor(target)
            If slotP >= 0
                dq.AdvanceBranch(slotP, "provoke", "Вернуться к заказчику после схватки", _pendingLine)
            EndIf
        EndIf
        SkyrimNetApi.DirectNarration(target.GetDisplayName() + " срывается на провокацию.", target, player)
        Return
    EndIf

    If _pendingApproach == "bribe"
        If outcome != "fail" && _pendingGold > 0 && player.GetGoldAmount() >= _pendingGold
            Form goldForm = Game.GetForm(0x0000000F)
            If goldForm
                player.RemoveItem(goldForm, _pendingGold, False, target)
            EndIf
        ElseIf player.GetGoldAmount() < _pendingGold
            outcome = "fail"
        EndIf
    EndIf

    If outcome == "fail"
        If _pendingApproach == "intimidate"
            CloseMorrowindView(True)
            ReleaseHeldActor(target)
            target.SetAV("Aggression", 2.0)
            target.StartCombat(player)
        EndIf
        SkyrimNetApi.DirectNarration(target.GetDisplayName() + " отвергает попытку (" + _pendingApproach + ").", target, player)
        Return
    EndIf

    ; Success or partial success on peaceful / bribe / intimidate: stand down peacefully & advance quests
    If fc
        fc.HoldFireAll(target)
    Else
        target.StopCombat()
        target.StopCombatAlarm()
        target.SetAV("Aggression", 0.0)
    EndIf
    If _pendingApproach == "intimidate"
        target.SetAV("Confidence", 0.0)
    EndIf

    If dq
        Int slot = dq.FindSlotForActor(target)
        If slot >= 0
            dq.AdvanceBranch(slot, _pendingApproach, "Доложить заказчику об исходе (" + _pendingApproach + ")", _pendingLine)
        EndIf
    EndIf
    If qa
        qa.TryResolveAssociatedQuests(target, _pendingApproach, _pendingLine)
    EndIf

    SkyrimNetApi.DirectNarration(target.GetDisplayName() + " принимает исход («" + _pendingApproach + "»).", target, player)
EndFunction

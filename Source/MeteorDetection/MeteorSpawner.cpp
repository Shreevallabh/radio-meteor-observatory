#include "MeteorSpawner.h"
#include "Camera/PlayerCameraManager.h"
#include "Components/StaticMeshComponent.h"
#include "Components/WidgetComponent.h"
#include "Engine/StaticMesh.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"
#include "HeadMountedDisplayFunctionLibrary.h"
#include "Materials/MaterialInstanceDynamic.h"
#include "Misc/CommandLine.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "UObject/ConstructorHelpers.h"

DEFINE_LOG_CATEGORY_STATIC(LogMeteor, Log, All);

namespace
{
    void GetFrustumTangents(const APlayerController* Player, const APlayerCameraManager* Camera,
        float& OutTanHalfH, float& OutTanHalfV)
    {
        int32 ViewW = 0;
        int32 ViewH = 0;
        Player->GetViewportSize(ViewW, ViewH);
        const float Aspect = (ViewW > 0 && ViewH > 0)
            ? static_cast<float>(ViewW) / static_cast<float>(ViewH)
            : (16.0f / 9.0f);
        const float HalfFovH = FMath::DegreesToRadians(FMath::Clamp(Camera->GetFOVAngle(), 60.0f, 130.0f) * 0.5f);
        OutTanHalfH = FMath::Tan(HalfFovH);
        OutTanHalfV = OutTanHalfH / Aspect;
    }
}

AMeteorSpawner::AMeteorSpawner()
{
    PrimaryActorTick.bCanEverTick = true;
    PrimaryActorTick.TickGroup = TG_PostUpdateWork;
    SetRootComponent(CreateDefaultSubobject<USceneComponent>(TEXT("Origin")));

    Panel = CreateDefaultSubobject<UWidgetComponent>(TEXT("Observation readout"));
    Panel->SetupAttachment(RootComponent);
    Panel->SetDrawSize(FVector2D(1120, 196));
    Panel->SetBlendMode(EWidgetBlendMode::Transparent);
    Panel->SetCollisionEnabled(ECollisionEnabled::NoCollision);
    Panel->SetCastShadow(false);
    Panel->SetWorldScale3D(FVector(0.182));

    static ConstructorHelpers::FObjectFinder<UStaticMesh> Plane(TEXT("/Engine/BasicShapes/Plane.Plane"));
    static ConstructorHelpers::FObjectFinder<UMaterialInterface> Trail(TEXT("/Game/Observatory/M_RadioTrail.M_RadioTrail"));
    TrailMesh = Plane.Object;
    TrailMaterial = Trail.Object;
}

void AMeteorSpawner::BeginPlay()
{
    Super::BeginPlay();
    FString Directory = FPaths::ProjectContentDir() / TEXT("Data");
    FParse::Value(FCommandLine::Get(), TEXT("MeteorDataDir="), Directory);
    Candidates.Open(Directory / TEXT("meteor_data.csv"), false);
    Markers.Open(Directory / TEXT("meteor_test.csv"), true);
    bAutoReplay = FParse::Param(FCommandLine::Get(), TEXT("MeteorReplay"));
    UpdatePanel();
    UE_LOG(LogMeteor, Display, TEXT("Watching %s for candidate and test events"), *Directory);
}

void AMeteorSpawner::Tick(float DeltaSeconds)
{
    Super::Tick(DeltaSeconds);
    APlayerController* Player = GetWorld()->GetFirstPlayerController();
    if (!Player || !Player->PlayerCameraManager)
    {
        return;
    }
    if (Player->WasInputKeyJustPressed(EKeys::H))
    {
        Panel->ToggleVisibility();
        bPanelPlaced = false;
    }
    if (bAutoReplay || Player->WasInputKeyJustPressed(EKeys::R))
    {
        bAutoReplay = false;
        ToggleReplay();
    }
    PositionPanel();
    AnimateTrails(DeltaSeconds);

    TimeToPoll -= DeltaSeconds;
    if (TimeToPoll <= 0)
    {
        PollFeeds();
        TimeToPoll = FMath::Max(0.1f, CheckInterval);
    }
    if (ReplayIndex != INDEX_NONE)
    {
        TimeToNext -= DeltaSeconds;
        if (TimeToNext <= 0)
        {
            if (ReplayIndex == Archive.Num())
            {
                ToggleReplay();
            }
            else
            {
                const FMeteorEvent& Event = Archive[ReplayIndex++];
                DisplayEvent(Event, false);
                TimeToNext = 3.5f; // Deliberately compressed exhibit cadence.
            }
        }
    }
}

void AMeteorSpawner::PositionPanel()
{
    const bool bHeadset = UHeadMountedDisplayFunctionLibrary::IsHeadMountedDisplayEnabled();
    if (bHeadset && bPanelPlaced)
    {
        return; // Keep the readout stable in the room while the visitor looks up.
    }
    const APlayerController* Player = GetWorld()->GetFirstPlayerController();
    const APlayerCameraManager* Camera = Player->PlayerCameraManager;
    if (bHeadset)
    {
        FRotator Bearing = Camera->GetCameraRotation();
        Bearing.Roll = 0;
        Bearing.Yaw -= 18.0f;
        Bearing.Pitch = -14.0f;
        const FVector Position = Camera->GetCameraLocation() + Bearing.Vector() * 200;
        Panel->SetWorldLocationAndRotation(Position, (-Bearing.Vector()).Rotation());
        bPanelPlaced = true;
        return;
    }

    float TanHalfH = 1.0f;
    float TanHalfV = 0.5625f;
    GetFrustumTangents(Player, Camera, TanHalfH, TanHalfV);
    const FRotationMatrix CamBasis(Camera->GetCameraRotation());
    const FVector CamForward = CamBasis.GetUnitAxis(EAxis::X);
    const FVector CamRight = CamBasis.GetUnitAxis(EAxis::Y);
    const FVector CamUp = CamBasis.GetUnitAxis(EAxis::Z);

    const float Dist = 200.0f;
    const float HalfW = Dist * TanHalfH;
    const float HalfH = Dist * TanHalfV;
    const FVector2D PanelSize = Panel->GetDrawSize() * Panel->GetComponentScale().Y;
    const float MarginX = HalfW * 0.06f;
    const float MarginY = HalfH * 0.08f;
    const float OffsetRight = FMath::Min(-HalfW + MarginX + PanelSize.X * 0.5f, 0.0f);
    const float OffsetUp = -HalfH + MarginY + PanelSize.Y * 0.5f;

    const FVector Position = Camera->GetCameraLocation()
        + CamForward * Dist
        + CamRight * OffsetRight
        + CamUp * OffsetUp;
    Panel->SetWorldLocationAndRotation(Position, (-CamForward).Rotation());
    bPanelPlaced = true;
}

void AMeteorSpawner::PollFeeds()
{
    TArray<FMeteorEvent> Events;
    Candidates.Poll(Events);
    LiveCount += Events.Num();
    if (ReplayIndex == INDEX_NONE)
    {
        for (const FMeteorEvent& Event : Events)
        {
            DisplayEvent(Event, false);
        }
    }

    // Keep both cursors current during replay. The detector always keeps logging.
    Events.Reset();
    Markers.Poll(Events);
    if (ReplayIndex == INDEX_NONE)
    {
        for (const FMeteorEvent& Event : Events)
        {
            DisplayEvent(Event, true);
        }
    }
}

void AMeteorSpawner::ToggleReplay()
{
    if (ReplayIndex != INDEX_NONE)
    {
        ReplayIndex = INDEX_NONE;
        UpdatePanel();
    }
    else
    {
        if (Archive.IsEmpty())
        {
            const FString Path = FPaths::ProjectContentDir() / TEXT("Data/geminids_2026_replay.csv");
            TArray<FString> Lines;
            FFileHelper::LoadFileToStringArray(Lines, *Path);
            for (const FString& Line : Lines)
            {
                FMeteorEvent Event;
                if (FMeteorEvent::Parse(Line, false, Event))
                {
                    Archive.Add(MoveTemp(Event));
                }
            }
            if (Archive.IsEmpty())
            {
                UE_LOG(LogMeteor, Warning, TEXT("Replay has no usable rows in %s"), *Path);
                return;
            }
        }
        ReplayIndex = 0;
        TimeToNext = 0;
        UE_LOG(LogMeteor, Display, TEXT("Starting replay of %d candidate events"), Archive.Num());
    }

    // Do not carry a test or historical trail into a different display mode.
    for (FVisibleTrail& Trail : Trails)
    {
        Trail.Plane->DestroyComponent();
    }
    Trails.Empty();
}

void AMeteorSpawner::DisplayEvent(const FMeteorEvent& Event, bool bTest)
{
    UpdatePanel(&Event, bTest);
    const TCHAR* Mode = bTest ? TEXT("Test") : ReplayIndex != INDEX_NONE ? TEXT("Replay") : TEXT("Candidate");
    UE_LOG(LogMeteor, Log, TEXT("%s %s: %d blocks, margin %.2f dB"), Mode, *Event.Id, Event.Blocks, Event.MarginDb);

    const APlayerController* Player = GetWorld()->GetFirstPlayerController();
    const APlayerCameraManager* Camera = Player->PlayerCameraManager;
    // A single station cannot recover direction. Use a repeatable illustrative path.
    FRandomStream Random(GetTypeHash(Event.Timestamp + Event.Id));
    float TanHalfH = 1.0f;
    float TanHalfV = 0.5625f;
    GetFrustumTangents(Player, Camera, TanHalfH, TanHalfV);
    const FRotationMatrix CamBasis(Camera->GetCameraRotation());
    const FVector CamForward = CamBasis.GetUnitAxis(EAxis::X);
    const FVector CamRight = CamBasis.GetUnitAxis(EAxis::Y);
    const FVector CamUp = CamBasis.GetUnitAxis(EAxis::Z);

    // Sample in camera frustum space so meteors span the wide horizontal sky
    // without spherical yaw-pitch coupling pushing them past the top edge.
    const float Side = Random.RandBool() ? 1.0f : -1.0f;
    const float ScreenX = Random.FRand() < 0.78f
        ? Side * Random.FRandRange(0.35f, 0.76f)
        : Random.FRandRange(-0.32f, 0.32f);
    constexpr float MinSkyZ = 0.18f; // Clear the 3.3 deg mountain silhouette with room for trail slope.
    const float ApproxLen = FMath::Sqrt(1.0f + FMath::Square(ScreenX * TanHalfH));
    const float HorizonY = (MinSkyZ * ApproxLen - CamForward.Z) / FMath::Max(0.25f, CamUp.Z * TanHalfV);
    const float MinScreenY = FMath::Clamp(HorizonY, -0.40f, 0.45f);
    const float ScreenY = Random.FRandRange(MinScreenY, 0.56f);

    const FVector Dir = (CamForward + CamRight * (ScreenX * TanHalfH) + CamUp * (ScreenY * TanHalfV)).GetSafeNormal();
    FRotator Aim = Dir.Rotation();
    Aim.Roll = 0;
    const FVector Center = Camera->GetCameraLocation() + Dir * 10000;
    const FVector Right = FRotationMatrix(Aim).GetUnitAxis(EAxis::Y);
    const FVector Down = -FRotationMatrix(Aim).GetUnitAxis(EAxis::Z);
    const float DirSign = (FMath::Abs(ScreenX) > 0.52f && Random.FRand() < 0.75f)
        ? -FMath::Sign(ScreenX)
        : (Random.RandBool() ? 1.0f : -1.0f);
    const FVector Path = Right * DirSign + Down * Random.FRandRange(0.3f, 0.65f);
    const float Strength = FMath::Clamp(0.75f + 0.45f * FMath::Sqrt(Event.MarginDb), 0.75f, 2.0f);
    const float EchoSeconds = Event.ReportedSeconds();

    if (SphereBlueprint)
    {
        // Existing template maps still use their original moving Niagara actor.
        const FTransform Spawn(Path.Rotation(), Center, FVector(Strength));
        if (AActor* Meteor = GetWorld()->SpawnActor<AActor>(SphereBlueprint, Spawn))
        {
            Meteor->SetLifeSpan(8);
        }
        return;
    }
    if (!TrailMesh || !TrailMaterial)
    {
        return;
    }
    constexpr int32 MaxTrails = 24;
    if (Trails.Num() >= MaxTrails)
    {
        Trails[0].Plane->DestroyComponent();
        Trails.RemoveAt(0);
    }
    // Separate fast optical entry from the brief fading ablation wake behind the head.
    const float FlashSeconds = FMath::Clamp(0.26f + 0.06f * EchoSeconds, 0.26f, 0.48f);
    const float WakeSeconds = FMath::Clamp(0.22f + 0.35f * EchoSeconds, 0.25f, 1.35f);

    FVisibleTrail& Trail = Trails.AddDefaulted_GetRef();
    Trail.Lifetime = FlashSeconds + WakeSeconds;
    Trail.Material = UMaterialInstanceDynamic::Create(TrailMaterial, this);
    Trail.Material->SetScalarParameterValue(TEXT("Strength"), Strength);
    Trail.Material->SetScalarParameterValue(TEXT("Age"), 0.0f);
    Trail.Material->SetScalarParameterValue(TEXT("FlashFrac"), FlashSeconds / Trail.Lifetime);
    Trail.Plane = NewObject<UStaticMeshComponent>(this);
    Trail.Plane->SetStaticMesh(TrailMesh);
    Trail.Plane->SetMaterial(0, Trail.Material);
    Trail.Plane->SetCollisionEnabled(ECollisionEnabled::NoCollision);
    Trail.Plane->SetCastShadow(false);
    const float Length = 38.0f + 9.0f * FMath::Min(EchoSeconds, 3.5f);
    const float Width = FMath::Max(4.8f, Length * 0.11f);
    const FQuat Orientation = FRotationMatrix::MakeFromXZ(Path, -Aim.Vector()).ToQuat();
    Trail.Plane->SetWorldTransform(FTransform(Orientation, Center, FVector(Length, Width, 1.0f)));
    Trail.Plane->RegisterComponent();
}

void AMeteorSpawner::AnimateTrails(float DeltaSeconds)
{
    for (int32 Index = Trails.Num() - 1; Index >= 0; --Index)
    {
        FVisibleTrail& Trail = Trails[Index];
        Trail.Age += DeltaSeconds;
        if (Trail.Age >= Trail.Lifetime)
        {
            Trail.Plane->DestroyComponent();
            Trails.RemoveAtSwap(Index);
        }
        else
        {
            Trail.Material->SetScalarParameterValue(TEXT("Age"), Trail.Age / Trail.Lifetime);
        }
    }
}

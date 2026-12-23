#include "ObservatoryGameMode.h"
#include "MeteorSpawner.h"
#include "Camera/CameraComponent.h"
#include "Engine/World.h"
#include "GameFramework/PlayerController.h"
#include "HeadMountedDisplayFunctionLibrary.h"

AObservatoryGameMode::AObservatoryGameMode()
{
    DefaultPawnClass = AObserverPawn::StaticClass();
}

void AObservatoryGameMode::StartPlay()
{
    GetWorld()->SpawnActor<AMeteorSpawner>();
    Super::StartPlay();
}

AObserverPawn::AObserverPawn()
{
    PrimaryActorTick.bCanEverTick = true;
    SetRootComponent(CreateDefaultSubobject<USceneComponent>(TEXT("Origin")));
    Camera = CreateDefaultSubobject<UCameraComponent>(TEXT("Observer"));
    Camera->SetupAttachment(RootComponent);
    Camera->bLockToHmd = true;
    // Wider desktop sky view; OpenXR overrides FieldOfView with the headset's native optics.
    Camera->FieldOfView = 106.0f;
    Camera->SetRelativeRotation(FRotator(11.0f, 0.0f, 0.0f));
}

void AObserverPawn::Tick(float DeltaSeconds)
{
    Super::Tick(DeltaSeconds);
    APlayerController* Player = Cast<APlayerController>(GetController());
    if (!Player || UHeadMountedDisplayFunctionLibrary::IsHeadMountedDisplayEnabled())
    {
        return;
    }
    float MouseX, MouseY;
    Player->GetInputMouseDelta(MouseX, MouseY);
    FRotator View = Camera->GetRelativeRotation();
    View.Yaw += MouseX * 0.12f;
    View.Pitch = FMath::Clamp(View.Pitch + MouseY * 0.12f, -65.0f, 85.0f);
    Camera->SetRelativeRotation(View);
}

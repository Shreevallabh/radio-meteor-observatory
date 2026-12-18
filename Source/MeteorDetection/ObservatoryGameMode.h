#pragma once

#include "CoreMinimal.h"
#include "GameFramework/GameModeBase.h"
#include "GameFramework/Pawn.h"
#include "ObservatoryGameMode.generated.h"

UCLASS()
class AObservatoryGameMode : public AGameModeBase
{
    GENERATED_BODY()
public:
    AObservatoryGameMode();
    virtual void StartPlay() override;
};

// The headset supplies tracking. Desktop users can look around with the mouse.
UCLASS()
class AObserverPawn : public APawn
{
    GENERATED_BODY()
public:
    AObserverPawn();
    virtual void Tick(float DeltaSeconds) override;

private:
    UPROPERTY()
    TObjectPtr<class UCameraComponent> Camera;
};

#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "MeteorFeed.h"
#include "MeteorSpawner.generated.h"

class UMaterialInterface;
class UMaterialInstanceDynamic;
class UWidgetComponent;

USTRUCT()
struct FVisibleTrail
{
    GENERATED_BODY()

    UPROPERTY()
    TObjectPtr<UStaticMeshComponent> Plane;

    UPROPERTY()
    TObjectPtr<UMaterialInstanceDynamic> Material;

    float Age = 0.0f;
    float Lifetime = 0.0f;
};

UCLASS()
class METEORDETECTION_API AMeteorSpawner : public AActor
{
    GENERATED_BODY()

public:
    AMeteorSpawner();
    virtual void BeginPlay() override;
    virtual void Tick(float DeltaSeconds) override;

    // Retain the serialized references in the two original prototype maps.
    UPROPERTY(EditAnywhere, Category = "Legacy")
    TSubclassOf<AActor> SphereBlueprint;

    UPROPERTY(EditAnywhere, Category = "Legacy")
    TSubclassOf<AActor> CubeBlueprint;

private:
    friend class FObservatoryReplayTest;
    void PollFeeds();
    void ToggleReplay();
    void DisplayEvent(const FMeteorEvent& Event, bool bTest);
    void AnimateTrails(float DeltaSeconds);
    void UpdatePanel(const FMeteorEvent* Event = nullptr, bool bTest = false);
    void PositionPanel();

    UPROPERTY()
    TObjectPtr<UWidgetComponent> Panel;

    UPROPERTY()
    TObjectPtr<UStaticMesh> TrailMesh;

    UPROPERTY()
    TObjectPtr<UMaterialInterface> TrailMaterial;

    UPROPERTY()
    TArray<FVisibleTrail> Trails;

    UPROPERTY(EditAnywhere, Category = "Observation", meta = (ClampMin = "0.1"))
    float CheckInterval = 0.25f;

    FMeteorFeed Candidates;
    FMeteorFeed Markers;
    TArray<FMeteorEvent> Archive;
    int32 ReplayIndex = INDEX_NONE;
    int32 LiveCount = 0;
    float TimeToNext = 0;
    float TimeToPoll = 0;
    bool bPanelPlaced = false;
    bool bAutoReplay = false;
};

// Fill out your copyright notice in the Description page of Project Settings.

#pragma once

#include "CoreMinimal.h"
#include "GameFramework/Actor.h"
#include "MeteorSpawner.generated.h"

UCLASS()
class METEORDETECTION_API AMeteorSpawner : public AActor
{
	GENERATED_BODY()
	
public:	
	// Sets default values for this actor's properties
	AMeteorSpawner();

	// This will hold our BP_MeteorSphere
	UPROPERTY(EditAnywhere, Category = "Spawning | Blueprints")
	TSubclassOf<AActor> SphereBlueprint;

	// This will hold our BP_MeteorCube
	UPROPERTY(EditAnywhere, Category = "Spawning | Blueprints")
	TSubclassOf<AActor> CubeBlueprint;

protected:
	// Called when the game starts or when spawned
	virtual void BeginPlay() override;

public:	
	// Called every frame
	virtual void Tick(float DeltaTime) override;

private:
	/** Full path to the CSV file we want to read */
	FString CSVFilePath;

	/** Keeps track of how many lines we've already processed */
	int32 ProcessedLineCount;

	/**
	 * Checks the CSV file for any new lines and spawns actors for them.
	 * We will call this in BeginPlay() and in Tick().
	 */
	void ReadAndSpawnNewMeteors();

	/**
	 * Takes a single line from the CSV and spawns the actor.
	 * We'll move our old spawning logic into this new helper function.
	 */
	void SpawnActorFromCSVLine(const FString& CSVLine);

	/** How often to check the CSV (in seconds) */
	UPROPERTY(EditAnywhere, Category = "Spawning | Settings")
	float CheckInterval = 1.0f;

	/** Tracks time passed since last check */
	float TimeSinceLastCheck = 0.0f;

};

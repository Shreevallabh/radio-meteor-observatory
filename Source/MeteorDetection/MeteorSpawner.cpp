#include "MeteorSpawner.h"
#include "HAL/PlatformFileManager.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"
#include "Math/UnrealMathUtility.h"

// Sets default values
AMeteorSpawner::AMeteorSpawner()
{
	PrimaryActorTick.bCanEverTick = true;
	ProcessedLineCount = 0;
}

// Called when the game starts or when spawned
void AMeteorSpawner::BeginPlay()
{
	Super::BeginPlay();

	// 1. Find the path to our CSV file
	// FPaths::ProjectContentDir() gets the "Content" folder of our project
	// We then add our subfolder and filename
	CSVFilePath = FPaths::ProjectContentDir() + TEXT("Data/meteor_data.csv");

	// 2. Do an initial read-through when the game starts
	ReadAndSpawnNewMeteors();
}

// Called every frame
void AMeteorSpawner::Tick(float DeltaTime)
{
	Super::Tick(DeltaTime);

	// Accumulate time for our performance timer
	TimeSinceLastCheck += DeltaTime;

	// Only read the hard drive if our interval has passed
	if (TimeSinceLastCheck >= CheckInterval)
	{
		ReadAndSpawnNewMeteors();
		TimeSinceLastCheck = 0.0f; // Reset the timer
	}
}

void AMeteorSpawner::ReadAndSpawnNewMeteors()
{
	if (!SphereBlueprint || !CubeBlueprint)
	{
		UE_LOG(LogTemp, Error, TEXT("MeteorSpawner is missing a Blueprint! Check Details panel."));
		return;
	}

	TArray<FString> FileLines;

	// 4. Load the raw text file into a TArray of FStrings (one string for each line)
	if (!FFileHelper::LoadFileToStringArray(FileLines, *CSVFilePath)) return;

	// 5. Check if new lines have been added
	int32 TotalLines = FileLines.Num();
	if (TotalLines > ProcessedLineCount)
	{
		// Loop from the last line we processed up to the new end of the file
		// We skip line 0 (the header) by starting at 1
		for (int32 i = FMath::Max(1, ProcessedLineCount); i < TotalLines; ++i)
		{
			SpawnActorFromCSVLine(FileLines[i]);
		}
		ProcessedLineCount = TotalLines;
	}
}

void AMeteorSpawner::SpawnActorFromCSVLine(const FString& CSVLine)
{
	// ---------------------------------------------------------
	// METADATA FIX 1: Ignore Session Headers
	// If the line starts with our '#' comment symbol, or is empty, skip it immediately.
	// ---------------------------------------------------------
	if (CSVLine.IsEmpty() || CSVLine.StartsWith("#")) return;

	TArray<FString> ParsedLine;
	CSVLine.ParseIntoArray(ParsedLine, TEXT(","));

	// ---------------------------------------------------------
	// METADATA FIX 2: Flexible Columns
	// We changed != 8 to < 8. This means it requires AT LEAST 8 columns for the 
	// physical spawning data, but will safely ignore any extra metadata columns on the right!
	// ---------------------------------------------------------
	if (ParsedLine.Num() < 8) return;

	FString ObjectType = ParsedLine[1];

	// 8. Get the data from the parsed array
	// We use FCString::Atof (ASCII to float) to convert text to numbers
	// SCALE: Read from CSV (calculated heavily in Python)
	float ScaleX = FCString::Atof(*ParsedLine[5]);
	float ScaleY = FCString::Atof(*ParsedLine[6]);
	float ScaleZ = FCString::Atof(*ParsedLine[7]);

	TSubclassOf<AActor> BlueprintToSpawn = nullptr;
	if (ObjectType == "Sphere") BlueprintToSpawn = SphereBlueprint;
	else if (ObjectType == "Cube") BlueprintToSpawn = CubeBlueprint;

	if (BlueprintToSpawn)
	{
		// 1. RANDOMIZE LOCATION: Spread across a massive 20,000 unit sky, high in the air
		float RandX = FMath::RandRange(-10000.0f, 10000.0f);
		float RandY = FMath::RandRange(-10000.0f, 10000.0f);
		float RandZ = FMath::RandRange(6000.0f, 12000.0f); // High altitude (60 to 120 meters up)
		FVector SpawnLocation(RandX, RandY, RandZ);

		// 2. RANDOMIZE TRAJECTORY: Aim any direction horizontally, slight downward pitch
		float RandPitch = FMath::RandRange(-30.0f, 10.0f);
		float RandYaw = FMath::RandRange(0.0f, 360.0f);
		FRotator SpawnRotation(RandPitch, RandYaw, 0.0f);

		// 3. APPLY SCALE
		FVector SpawnScale(ScaleX, ScaleY, ScaleZ);
		FTransform SpawnTransform(SpawnRotation, SpawnLocation, SpawnScale);

		// 4. SPAWN ACTOR
		AActor* SpawnedActor = GetWorld()->SpawnActor<AActor>(BlueprintToSpawn, SpawnTransform);

		if (SpawnedActor)
		{
			// 5. GARBAGE COLLECTION: Ensure actor deletes itself after flying so it doesn't crash the game!
			SpawnedActor->SetLifeSpan(6.0f);
		}
	}
}
#include "MeteorSpawner.h"

// We need these new includes for file management
#include "HAL/PlatformFileManager.h"
#include "Misc/FileHelper.h"
#include "Misc/Paths.h"

// Sets default values
AMeteorSpawner::AMeteorSpawner()
{
	// Set this actor to call Tick() every frame. We need this for the live update.
	PrimaryActorTick.bCanEverTick = true;

	// Initialize our line counter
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

	// Accumulate time
	TimeSinceLastCheck += DeltaTime;

	// Only check the hard drive to read the csv file if our interval has passed
	if (TimeSinceLastCheck >= CheckInterval)
	{
		ReadAndSpawnNewMeteors();
		TimeSinceLastCheck = 0.0f; // Reset the timer
	}
}

/**
 * Checks the CSV file for any new lines and spawns actors for them.
 */
void AMeteorSpawner::ReadAndSpawnNewMeteors()
{
	// Check that our Blueprints are set before we try to read
	if (!SphereBlueprint || !CubeBlueprint)
	{
		UE_LOG(LogTemp, Error, TEXT("MeteorSpawner is missing a Blueprint! Check Details panel."));
		return;
	}

	// 4. Load the raw text file into a TArray of FStrings (one string for each line)
	TArray<FString> FileLines;
	if (!FFileHelper::LoadFileToStringArray(FileLines, *CSVFilePath))
	{
		// This will fire if the file is missing or locked
		// It's normal for it to fire once if the "writer" app has the file open
		return;
	}

	// 5. Check if new lines have been added
	int32 TotalLines = FileLines.Num();
	if (TotalLines > ProcessedLineCount)
	{
		// Loop from the last line we processed up to the new end of the file
		// We skip line 0 (the header) by starting at 1
		for (int32 i = FMath::Max(1, ProcessedLineCount); i < TotalLines; ++i)
		{
			// Process the new line
			SpawnActorFromCSVLine(FileLines[i]);
		}

		// 6. Update our counter so we don't process these lines again
		ProcessedLineCount = TotalLines;
	}
}

/**
 * Takes a single line from the CSV and spawns the actor.
 */
void AMeteorSpawner::SpawnActorFromCSVLine(const FString& CSVLine)
{
	// 7. Parse the CSV line. We split the string by the comma delimiter.
	TArray<FString> ParsedLine;
	CSVLine.ParseIntoArray(ParsedLine, TEXT(","));

	// We expect 8 columns: RowName, ObjectType, LocX, LocY, LocZ, ScaleX, ScaleY, ScaleZ
	if (ParsedLine.Num() != 8)
	{
		UE_LOG(LogTemp, Warning, TEXT("Failed to parse line (wrong column count): %s"), *CSVLine);
		return;
	}

	// 8. Get the data from the parsed array
	// We use FCString::Atof (ASCII to float) to convert text to numbers
	FString ObjectType = ParsedLine[1];
	float LocX = FCString::Atof(*ParsedLine[2]);
	float LocY = FCString::Atof(*ParsedLine[3]);
	float LocZ = FCString::Atof(*ParsedLine[4]);
	//float ScaleX = FCString::Atof(*ParsedLine[5]);
	//float ScaleY = FCString::Atof(*ParsedLine[6]);
	//float ScaleZ = FCString::Atof(*ParsedLine[7]);

	// We read the scale from the CSV, but we will OVERRIDE location
	float ScaleX = FCString::Atof(*ParsedLine[5]);
	float ScaleY = FCString::Atof(*ParsedLine[6]);
	float ScaleZ = FCString::Atof(*ParsedLine[7]);

	// 9. Choose which Blueprint to spawn
	TSubclassOf<AActor> BlueprintToSpawn = nullptr;
	if (ObjectType == "Sphere")
	{
		BlueprintToSpawn = SphereBlueprint;
	}
	else if (ObjectType == "Cube")
	{
		BlueprintToSpawn = CubeBlueprint;
	}

	// 10. If we have a valid Blueprint, spawn it
	if (BlueprintToSpawn)
	{
		//FVector SpawnLocation(LocX, LocY, LocZ);
		//FVector SpawnScale(ScaleX, ScaleY, ScaleZ);
		//FRotator SpawnRotation = FRotator::ZeroRotator;
		//FTransform SpawnTransform(SpawnRotation, SpawnLocation, SpawnScale);

		//GetWorld()->SpawnActor<AActor>(BlueprintToSpawn, SpawnTransform);

		//UE_LOG(LogTemp, Log, TEXT("LIVE SPAWN: %s at %s"), *ObjectType, *SpawnLocation.ToString());
		// 1. RANDOMIZE LOCATION: Spread across a massive 20,000 unit sky, high in the air
		float RandX = FMath::RandRange(-10000.0f, 10000.0f);
		float RandY = FMath::RandRange(-10000.0f, 10000.0f);
		float RandZ = FMath::RandRange(4000.0f, 10000.0f); // High altitude
		FVector SpawnLocation(RandX, RandY, RandZ);

		// 2. RANDOMIZE TRAJECTORY: Aim any direction horizontally, slight downward pitch
		float RandPitch = FMath::RandRange(-30.0f, 10.0f);
		float RandYaw = FMath::RandRange(0.0f, 360.0f);
		FRotator SpawnRotation(RandPitch, RandYaw, 0.0f);

		FVector SpawnScale(ScaleX, ScaleY, ScaleZ);
		FTransform SpawnTransform(SpawnRotation, SpawnLocation, SpawnScale);

		// 3. Spawn the actor and store a reference to it
		AActor* SpawnedActor = GetWorld()->SpawnActor<AActor>(BlueprintToSpawn, SpawnTransform);

		UE_LOG(LogTemp, Log, TEXT("LIVE SPAWN: %s at %s"), *ObjectType, *SpawnLocation.ToString());

		if (SpawnedActor)
		{
			// 4. SELF-DESTRUCT: Tell the engine to destroy this actor after 6 seconds
			// This prevents lag and keeps your VR scene running smoothly!
			SpawnedActor->SetLifeSpan(10.0f);
		}
	}
}
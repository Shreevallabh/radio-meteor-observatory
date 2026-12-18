using UnrealBuildTool;

public class MeteorDetection : ModuleRules
{
    public MeteorDetection(ReadOnlyTargetRules target) : base(target)
    {
        PCHUsage = PCHUsageMode.UseExplicitOrSharedPCHs;
        PublicDependencyModuleNames.AddRange(new[] { "Core", "CoreUObject", "Engine", "InputCore", "EnhancedInput", "Niagara" });
        PrivateDependencyModuleNames.AddRange(new[] { "Slate", "SlateCore", "UMG", "XRBase" });

        // Package the curated Geminids 2026 archive as an ordinary CSV file for standalone replay.
        RuntimeDependencies.Add("$(ProjectDir)/Content/Data/geminids_2026_replay.csv",
            StagedFileType.NonUFS);
    }
}

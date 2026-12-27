using UnrealBuildTool;
using System.Collections.Generic;

public class MeteorDetectionEditorTarget : TargetRules
{
	public MeteorDetectionEditorTarget(TargetInfo Target) : base(Target)
	{
		Type = TargetType.Editor;
		DefaultBuildSettings = BuildSettingsVersion.V7;

		ExtraModuleNames.AddRange( new string[] { "MeteorDetection" } );
	}
}

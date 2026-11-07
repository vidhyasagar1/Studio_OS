using System.IO;
using StudioOS.Game;
using UnityEditor;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace StudioOS.Validation
{
    /// <summary>Test fixture setup: builds Assets/Scenes/Main.unity (ground, player, follow camera, light, enemy, interactable, smoke run)
    /// and registers it in the build settings. Invoked once with -executeMethod StudioOS.Validation.SceneBuilder.Build.</summary>
    public static class SceneBuilder
    {
        public static void Build()
        {
            var scene = EditorSceneManager.NewScene(NewSceneSetup.EmptyScene, NewSceneMode.Single);

            GameObject ground = GameObject.CreatePrimitive(PrimitiveType.Plane);
            ground.name = "Ground";
            ground.transform.localScale = new Vector3(5f, 1f, 5f);

            GameObject player = GameObject.CreatePrimitive(PrimitiveType.Capsule);
            player.name = "Player";
            player.transform.position = new Vector3(0f, 1f, 0f);
            Rigidbody rb = player.AddComponent<Rigidbody>();
            rb.constraints = RigidbodyConstraints.FreezeRotation;
            PlayerMovement movement = player.AddComponent<PlayerMovement>();
            Health health = player.AddComponent<Health>();
            PlayerInteractor interactor = player.AddComponent<PlayerInteractor>();

            GameObject cam = new GameObject("Main Camera");
            cam.tag = "MainCamera";
            cam.AddComponent<Camera>();
            cam.AddComponent<AudioListener>();
            CameraFollow follow = cam.AddComponent<CameraFollow>();
            follow.target = player.transform;
            cam.transform.position = player.transform.position + follow.offset;
            cam.transform.rotation = Quaternion.Euler(45f, 0f, 0f);

            GameObject lightObject = new GameObject("Directional Light");
            Light light = lightObject.AddComponent<Light>();
            light.type = LightType.Directional;
            lightObject.transform.rotation = Quaternion.Euler(50f, -30f, 0f);

            GameObject enemy = GameObject.CreatePrimitive(PrimitiveType.Cube);
            enemy.name = "Enemy";
            enemy.transform.position = new Vector3(6f, 0.5f, 6f);
            EnemyAI ai = enemy.AddComponent<EnemyAI>();
            ai.target = player.transform;
            enemy.AddComponent<Health>();

            GameObject crate = GameObject.CreatePrimitive(PrimitiveType.Cube);
            crate.name = "Interactable Crate";
            crate.transform.position = new Vector3(-3f, 0.5f, 0f);
            Interactable crateInteractable = crate.AddComponent<Interactable>();

            GameObject smoke = new GameObject("SmokeRun");
            SmokeRun run = smoke.AddComponent<SmokeRun>();
            run.player = movement;
            run.playerHealth = health;
            run.interactor = interactor;
            run.interactable = crateInteractable;

            Directory.CreateDirectory("Assets/Scenes");
            EditorSceneManager.SaveScene(scene, "Assets/Scenes/Main.unity");
            EditorBuildSettings.scenes = new[] { new EditorBuildSettingsScene("Assets/Scenes/Main.unity", true) };
            AssetDatabase.SaveAssets();
            Debug.Log("STUDIOOS_SETUP: scene built with " + scene.rootCount + " root objects");
        }
    }
}

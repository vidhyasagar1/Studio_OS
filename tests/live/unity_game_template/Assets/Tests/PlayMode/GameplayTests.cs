using System.Collections;
using NUnit.Framework;
using StudioOS.Game;
using UnityEngine;
using UnityEngine.TestTools;

namespace StudioOS.Game.Tests.PlayMode
{
    public class GameplayTests
    {
        private GameObject ground;
        private GameObject player;
        private Health playerHealth;
        private PlayerMovement movement;

        [SetUp]
        public void SetUp()
        {
            ground = GameObject.CreatePrimitive(PrimitiveType.Plane);
            ground.transform.localScale = new Vector3(10f, 1f, 10f);
            player = GameObject.CreatePrimitive(PrimitiveType.Capsule);
            player.transform.position = new Vector3(0f, 1f, 0f);
            Rigidbody rb = player.AddComponent<Rigidbody>();
            rb.constraints = RigidbodyConstraints.FreezeRotation;
            movement = player.AddComponent<PlayerMovement>();
            movement.useOverride = true;
            playerHealth = player.AddComponent<Health>();
            playerHealth.Configure(100);
        }

        [TearDown]
        public void TearDown()
        {
            foreach (var go in Object.FindObjectsOfType<GameObject>()) Object.Destroy(go);
        }

        [UnityTest]
        public IEnumerator PlayerMovesInTheDirectionOfTheInput()
        {
            Vector3 start = player.transform.position;
            movement.overrideInput = new Vector2(1f, 0f);
            yield return new WaitForSeconds(0.6f);
            Assert.Greater(player.transform.position.x - start.x, 1.0f, "player should have moved right");
            Assert.AreEqual(start.z, player.transform.position.z, 0.2f);
        }

        [UnityTest]
        public IEnumerator PlayerStopsWhenInputStops()
        {
            movement.overrideInput = new Vector2(0f, 1f);
            yield return new WaitForSeconds(0.3f);
            movement.overrideInput = Vector2.zero;
            yield return new WaitForSeconds(0.2f);
            float z = player.transform.position.z;
            yield return new WaitForSeconds(0.3f);
            Assert.AreEqual(z, player.transform.position.z, 0.05f);
        }

        [UnityTest]
        public IEnumerator EnemyChasesAndDamagesThePlayer()
        {
            var enemy = GameObject.CreatePrimitive(PrimitiveType.Cube);
            enemy.transform.position = new Vector3(6f, 0.5f, 0f);
            var ai = enemy.AddComponent<EnemyAI>();
            ai.target = player.transform;
            ai.damage = 10;
            ai.cooldown = 0.2f;
            float startDistance = Vector3.Distance(enemy.transform.position, player.transform.position);
            yield return new WaitForSeconds(0.5f);
            Assert.Less(Vector3.Distance(enemy.transform.position, player.transform.position), startDistance, "enemy should close in");
            float waited = 0f;
            while (playerHealth.Current == playerHealth.Max && waited < 8f)
            {
                waited += Time.deltaTime;
                yield return null;
            }
            Assert.Less(playerHealth.Current, playerHealth.Max, "enemy should have hit the player");
        }

        [UnityTest]
        public IEnumerator EnemyStopsAttackingADeadPlayer()
        {
            playerHealth.Configure(10);
            var enemy = GameObject.CreatePrimitive(PrimitiveType.Cube);
            enemy.transform.position = new Vector3(1f, 0.5f, 0f);
            var ai = enemy.AddComponent<EnemyAI>();
            ai.target = player.transform;
            ai.damage = 10;
            ai.cooldown = 0.1f;
            yield return new WaitForSeconds(1.0f);
            Assert.IsTrue(playerHealth.IsDead);
            Assert.AreEqual(0, playerHealth.Current);
        }

        [UnityTest]
        public IEnumerator InteractionRaisesTheEventForTheNearestInRangeObject()
        {
            var near = new GameObject("near");
            near.transform.position = player.transform.position + new Vector3(1f, 0f, 0f);
            var nearI = near.AddComponent<Interactable>();
            var far = new GameObject("far");
            far.transform.position = player.transform.position + new Vector3(30f, 0f, 0f);
            var farI = far.AddComponent<Interactable>();
            GameObject who = null;
            nearI.Interacted += g => who = g;
            var interactor = player.AddComponent<PlayerInteractor>();
            yield return null;
            Assert.IsTrue(interactor.TryInteract());
            Assert.AreEqual(1, nearI.Uses);
            Assert.AreEqual(0, farI.Uses);
            Assert.AreSame(player, who);
        }

        [UnityTest]
        public IEnumerator InteractionDoesNothingWhenNothingIsInRange()
        {
            var far = new GameObject("far");
            far.transform.position = player.transform.position + new Vector3(30f, 0f, 0f);
            var farI = far.AddComponent<Interactable>();
            var interactor = player.AddComponent<PlayerInteractor>();
            yield return null;
            Assert.IsFalse(interactor.TryInteract());
            Assert.AreEqual(0, farI.Uses);
        }

        [UnityTest]
        public IEnumerator CameraFollowsThePlayer()
        {
            var camGo = new GameObject("cam");
            var follow = camGo.AddComponent<CameraFollow>();
            follow.target = player.transform;
            movement.overrideInput = new Vector2(1f, 0f);
            yield return new WaitForSeconds(0.3f);
            yield return null;
            Vector3 expected = CameraFollow.ComputePosition(player.transform.position, follow.offset);
            Assert.AreEqual(expected.x, camGo.transform.position.x, 0.5f);
            Assert.AreEqual(expected.y, camGo.transform.position.y, 0.5f);
        }
    }
}

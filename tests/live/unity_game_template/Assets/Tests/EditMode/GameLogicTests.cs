using System;
using NUnit.Framework;
using StudioOS.Game;
using UnityEngine;

namespace StudioOS.Game.Tests.EditMode
{
    public class HealthTests
    {
        private static Health Make(int max)
        {
            var go = new GameObject("h");
            var h = go.AddComponent<Health>();
            h.Configure(max);
            return h;
        }

        [Test]
        public void StartsFull()
        {
            var h = Make(50);
            Assert.AreEqual(50, h.Current);
            Assert.IsFalse(h.IsDead);
        }

        [Test]
        public void DamageIsAppliedAndClampedAtZero()
        {
            var h = Make(30);
            Assert.AreEqual(20, h.TakeDamage(20));
            Assert.AreEqual(10, h.Current);
            Assert.AreEqual(10, h.TakeDamage(999));
            Assert.AreEqual(0, h.Current);
            Assert.IsTrue(h.IsDead);
        }

        [Test]
        public void DeadTargetsTakeNoFurtherDamageAndCannotBeHealed()
        {
            var h = Make(10);
            h.TakeDamage(10);
            Assert.AreEqual(0, h.TakeDamage(5));
            Assert.AreEqual(0, h.Heal(5));
            Assert.AreEqual(0, h.Current);
        }

        [Test]
        public void HealIsCappedAtMax()
        {
            var h = Make(100);
            h.TakeDamage(40);
            Assert.AreEqual(40, h.Heal(500));
            Assert.AreEqual(100, h.Current);
        }

        [Test]
        public void NegativeAmountsAreRejected()
        {
            var h = Make(10);
            Assert.Throws<ArgumentOutOfRangeException>(() => h.TakeDamage(-1));
            Assert.Throws<ArgumentOutOfRangeException>(() => h.Heal(-1));
            Assert.Throws<ArgumentOutOfRangeException>(() => h.Configure(0));
        }

        [Test]
        public void DiedIsRaisedExactlyOnce()
        {
            var h = Make(10);
            int died = 0;
            h.Died += _ => died++;
            h.TakeDamage(4);
            Assert.AreEqual(0, died);
            h.TakeDamage(6);
            h.TakeDamage(6);
            Assert.AreEqual(1, died);
        }
    }

    public class MovementAndCameraTests
    {
        [Test]
        public void NoInputMeansNoVelocity()
        {
            Assert.AreEqual(Vector3.zero, PlayerMovement.ComputeVelocity(Vector2.zero, 5f));
        }

        [Test]
        public void DiagonalMovementIsNotFasterThanStraight()
        {
            float straight = PlayerMovement.ComputeVelocity(new Vector2(1f, 0f), 5f).magnitude;
            float diagonal = PlayerMovement.ComputeVelocity(new Vector2(1f, 1f), 5f).magnitude;
            Assert.AreEqual(5f, straight, 1e-4f);
            Assert.AreEqual(5f, diagonal, 1e-4f);
        }

        [Test]
        public void InputMapsToTheGroundPlane()
        {
            Vector3 v = PlayerMovement.ComputeVelocity(new Vector2(0f, 1f), 2f);
            Assert.AreEqual(new Vector3(0f, 0f, 2f), v);
        }

        [Test]
        public void CameraKeepsItsOffsetFromTheTarget()
        {
            Vector3 p = CameraFollow.ComputePosition(new Vector3(3f, 1f, -2f), new Vector3(0f, 8f, -8f));
            Assert.AreEqual(new Vector3(3f, 9f, -10f), p);
        }
    }

    public class EnemyLogicTests
    {
        [Test]
        public void AttacksOnlyWithinRange()
        {
            Assert.IsTrue(EnemyAI.ShouldAttack(1.5f, 1.5f));
            Assert.IsTrue(EnemyAI.ShouldAttack(0.2f, 1.5f));
            Assert.IsFalse(EnemyAI.ShouldAttack(1.51f, 1.5f));
        }

        [Test]
        public void StepTowardMovesCloserWithoutOvershooting()
        {
            Vector3 from = new Vector3(0f, 0.5f, 0f);
            Vector3 to = new Vector3(10f, 0.5f, 0f);
            Assert.AreEqual(new Vector3(3f, 0.5f, 0f), EnemyAI.StepToward(from, to, 3f));
            Assert.AreEqual(new Vector3(10f, 0.5f, 0f), EnemyAI.StepToward(from, to, 50f));
        }

        [Test]
        public void StepTowardKeepsTheEnemyOnItsOwnHeight()
        {
            Vector3 p = EnemyAI.StepToward(new Vector3(0f, 0.5f, 0f), new Vector3(4f, 9f, 0f), 1f);
            Assert.AreEqual(0.5f, p.y, 1e-5f);
        }
    }
}

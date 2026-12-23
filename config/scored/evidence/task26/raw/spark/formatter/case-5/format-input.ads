package Flow_Contracts
  with SPARK_Mode
is
   X : Integer := 0;
   procedure Step
   with Global => (In_Out => X), Depends => (X => X);
end Flow_Contracts;

